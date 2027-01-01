import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter, Routes, Route, useLocation } from 'react-router-dom'
import Specs, { displayStatus, SpecBody, cleanPreviewSnippet } from './Specs'

vi.mock('../lib/api', async (importOriginal) => ({
  ApiError: (await importOriginal<typeof import('../lib/api')>()).ApiError,
  api: {
    get: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn(),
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

import { api, ApiError } from '../lib/api'
import { enterDemoMode, exitDemoMode } from '../lib/demoMode'
import { bumpSpecs } from '../lib/sidebarBus'
import { useAppStore } from '../stores/app'

const mockedApiGet = vi.mocked(api.get)
const mockedApiPost = vi.mocked(api.post)

const mockDocsResponse = {
  docs: [
    {
      path: 'docs/draft/onboarding-flow.md',
      filename: 'onboarding-flow.md',
      title: 'onboarding flow',
      status: 'draft',
      created_at: '2026-04-01T00:00:00Z',
      promoted_at: '',
      body: 'Plan the onboarding experience.\n\n- [ ] wizard shows on first launch\n- [ ] user can skip',
      acceptance_criteria: [
        { text: 'wizard shows on first launch', checked: false },
        { text: 'user can skip', checked: false },
      ],
    },
    {
      path: 'docs/spec/auth-system.md',
      filename: 'auth-system.md',
      title: 'auth system',
      status: 'spec',
      created_at: '2026-03-15T00:00:00Z',
      promoted_at: '2026-03-20T00:00:00Z',
      body: '## Overview\nAuth system design.\n\n- [ ] sign in flow\n- [ ] sign out flow',
      task_summary: { total: 2, open: 2, closed: 0 },
    },
    {
      path: 'docs/spec/dashboard-redesign.md',
      filename: 'dashboard-redesign.md',
      title: 'dashboard redesign',
      status: 'in-progress',
      created_at: '2026-02-10T00:00:00Z',
      promoted_at: '2026-02-15T00:00:00Z',
      body: '- [x] new layout\n- [ ] dark mode',
      task_summary: { total: 4, open: 2, closed: 2 },
      acceptance_criteria: [
        { text: 'new layout', checked: true },
        { text: 'dark mode', checked: false },
      ],
    },
    {
      path: 'docs/spec/settings-page.md',
      filename: 'settings-page.md',
      title: 'settings page',
      status: 'complete',
      created_at: '2026-01-05T00:00:00Z',
      promoted_at: '2026-01-10T00:00:00Z',
      body: '- [x] user preferences\n- [x] theme toggle',
      task_summary: { total: 2, open: 0, closed: 2 },
      acceptance_criteria: [
        { text: 'user preferences', checked: true },
        { text: 'theme toggle', checked: true },
      ],
    },
  ],
}

function renderSpecs() {
  return render(
    <MemoryRouter>
      <Specs />
    </MemoryRouter>
  )
}

function switchToSpecsTab() {
  fireEvent.click(screen.getByTestId('plan-type-filter-specs'))
}

function openSpecOverflow(card: Element) {
  const btn = card.querySelector('[data-testid="spec-overflow-button"]') as HTMLElement
  expect(btn).not.toBeNull()
  fireEvent.click(btn)
}

function openPlanOverflow(card: Element) {
  const btn = card.querySelector('[data-testid="plan-overflow-button"]') as HTMLElement
  expect(btn).not.toBeNull()
  fireEvent.click(btn)
}

describe('Specs page', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') return Promise.resolve(mockDocsResponse)
      // Default: no plan templates. The "Start from a template" tests
      // below override this per-test.
      if (path === '/specs/templates') return Promise.resolve({ templates: [] })
      // Return empty tasks for linked tasks endpoint
      if (path.includes('/tasks')) return Promise.resolve({ tasks: [] })
      // Preflight check inside buildSpec: return empty conflicts so the build POST fires
      if (path.includes('spawn-preflight')) return Promise.resolve({ conflicts: [] })
      return Promise.resolve({})
    })
    mockedApiPost.mockResolvedValue({ result: 'ok', task_ids: [] })
  })

  it('renders specs from API data', async () => {
    renderSpecs()
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalledWith('/specs'))
    switchToSpecsTab()
    fireEvent.click(screen.getByTestId('stage-filter-all'))
    await waitFor(() => {
      expect(screen.getByText('onboarding flow')).toBeInTheDocument()
    })
    expect(screen.getByText('auth system')).toBeInTheDocument()
  })

  it('calls api.get with /specs on mount', async () => {
    renderSpecs()

    await waitFor(() => {
      expect(mockedApiGet).toHaveBeenCalledWith('/specs')
    })
  })

  it('shows the page title', async () => {
    renderSpecs()

    const heading = screen.getAllByRole('heading', { name: 'Plans' })[0]
    expect(heading).toBeInTheDocument()
  })

  it('onboarding banner uses "Plans" vocabulary and light-mode-readable colors', async () => {
    localStorage.removeItem('specs-onboarding-dismissed')
    renderSpecs()

    const banner = await screen.findByRole('heading', { name: 'What are Plans?' })
    expect(banner).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'What are Specs?' })).toBeNull()
    expect(screen.getByText(/Plans brings together formal Specs/i)).toBeInTheDocument()

    const bannerContainer = banner.closest('[data-testid="specs-onboarding"]')!
    expect(bannerContainer).not.toBeNull()
    expect(bannerContainer.className).toMatch(/bg-slate-100/)
    expect(banner.className).toMatch(/text-slate-900/)
    expect(bannerContainer).toHaveTextContent('Add them here or tell an AI to in chat.')

    const heading = screen.getByRole('heading', { name: 'Plans' })
    expect(heading.compareDocumentPosition(bannerContainer) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('count badge shows specs that are not done', async () => {
    renderSpecs()

    // 4 docs in the fixture, 1 of them done: the header pill counts only
    // the 3 still in play, matching the All tab (→2624).
    await waitFor(() => {
      const badge = document.querySelector('.bg-blue-500.text-white.text-xs.rounded-full')
      expect(badge).not.toBeNull()
      expect(badge!.textContent).toBe('3')
    })
  })

  it('shows filter tabs with all status counts on the Specs tab', async () => {
    renderSpecs()
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalledWith('/specs'))
    // Status pills only appear on the Specs tab
    expect(screen.queryByTestId('stage-filter-draft')).not.toBeInTheDocument()
    switchToSpecsTab()
    // Stage filter pills: All, Draft, Ready, In Progress
    expect(screen.getByTestId('stage-filter-all')).toBeInTheDocument()
    expect(screen.getByTestId('stage-filter-draft')).toBeInTheDocument()
    expect(screen.getByTestId('stage-filter-ready')).toBeInTheDocument()
    expect(screen.getByTestId('stage-filter-in_progress')).toBeInTheDocument()
  })

  it('complete spec renders StageChip with "Done" not "In Progress"', async () => {
    renderSpecs()
    // Done specs live behind the Completed specs button on the Specs tab (→2624).
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalledWith('/specs'))
    switchToSpecsTab()
    fireEvent.click(screen.getByTestId('show-history-button'))
    await waitFor(() => expect(screen.getByText('settings page')).toBeInTheDocument())
    const cards = screen.getAllByTestId('spec-card')
    const settingsCard = cards.find(c => c.textContent?.includes('settings page'))!
    const chip = settingsCard.querySelector('[data-testid="stage-chip"]')
    expect(chip).not.toBeNull()
    expect(chip!.textContent).toBe('Done')
    expect(chip!.textContent).not.toBe('In Progress')
  })

  it('replaces the Done filter pill with the Completed specs button (→2624)', async () => {
    renderSpecs()
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalledWith('/specs'))
    switchToSpecsTab()
    expect(screen.queryByTestId('stage-filter-complete')).not.toBeInTheDocument()
    expect(screen.getByTestId('show-history-button')).toBeInTheDocument()
    expect(screen.getByTestId('show-history-button').textContent).toContain('Completed specs')
  })

  it('New Spec button is always enabled', async () => {
    renderSpecs()

    await waitFor(() => {
      expect(mockedApiGet).toHaveBeenCalled()
    })

    const button = screen.getByRole('button', { name: 'New Spec' })
    expect(button).not.toBeDisabled()
  })

  it('clicking New Spec opens the SpecWizard', async () => {
    renderSpecs()

    await waitFor(() => {
      expect(mockedApiGet).toHaveBeenCalled()
    })

    expect(screen.queryByTestId('spec-wizard')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'New Spec' }))

    expect(screen.getByTestId('spec-wizard')).toBeInTheDocument()
  })

  it('spec row does not render a status-badge chip (Bug B fix →1620)', async () => {
    renderSpecs()
    await waitFor(() => expect(screen.getByText('onboarding flow')).toBeInTheDocument())
    expect(screen.queryAllByTestId('status-badge')).toHaveLength(0)
  })

  it('shows spec-progress-strip with verified and built counts on the spec card', async () => {
    renderSpecs()

    await waitFor(() => {
      expect(screen.getByText('dashboard redesign')).toBeInTheDocument()
    })

    // dashboard redesign: 1/2 criteria checked, task_summary 2/4 closed
    const strips = screen.getAllByTestId('spec-progress-strip')
    expect(strips.length).toBeGreaterThanOrEqual(1)
    // uses "built" not bare "tasks"
    expect(screen.getByText(/2\/4 built/)).toBeInTheDocument()
    // old "N of N done" format must not appear
    expect(screen.queryByText(/\d+ of \d+ done/)).not.toBeInTheDocument()
  })

  it('strip shows Ready label when all criteria are verified', async () => {
    renderSpecs()

    // settings page has all criteria checked; it is done, so it lives
    // behind the Completed specs button on the Specs tab (→2624)
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalledWith('/specs'))
    switchToSpecsTab()
    fireEvent.click(screen.getByTestId('show-history-button'))
    await waitFor(() => expect(screen.getByText('settings page')).toBeInTheDocument())
    const cards = screen.getAllByTestId('spec-card')
    const settingsCard = cards.find(c => c.textContent?.includes('settings page'))!
    expect(settingsCard).toBeDefined()

    const strip = settingsCard.querySelector('[data-testid="spec-progress-strip"]')
    expect(strip).not.toBeNull()
    const readyLabel = strip!.querySelector('[data-testid="ready-to-build-label"]')
    expect(readyLabel).not.toBeNull()
    expect(readyLabel!.textContent).toBe('Ready')
    expect(strip!.textContent).toContain('verified')
  })

  it('strip does not show Ready label when some criteria are not verified', async () => {
    renderSpecs()

    // dashboard redesign: 1 of 2 criteria checked, not all done
    await waitFor(() => expect(screen.getByText('dashboard redesign')).toBeInTheDocument())
    const cards = screen.getAllByTestId('spec-card')
    const dashCard = cards.find(c => c.textContent?.includes('dashboard redesign'))!
    expect(dashCard).toBeDefined()

    const strip = dashCard.querySelector('[data-testid="spec-progress-strip"]')
    expect(strip).not.toBeNull()
    expect(strip!.querySelector('[data-testid="ready-to-build-label"]')).toBeNull()
  })

  it('expands detail view on card click', async () => {
    renderSpecs()

    await waitFor(() => {
      expect(screen.getByText('auth system')).toBeInTheDocument()
    })

    // Click on auth system card
    const cards = screen.getAllByTestId('spec-card')
    const authCard = cards.find(c => c.textContent?.includes('auth system'))!
    fireEvent.click(authCard)

    await waitFor(() => {
      expect(screen.getByTestId('spec-detail')).toBeInTheDocument()
    })
  })

  it('shows acceptance criteria in expanded detail', async () => {
    renderSpecs()

    await waitFor(() => {
      expect(screen.getByText('auth system')).toBeInTheDocument()
    })

    // Expand auth system
    const cards = screen.getAllByTestId('spec-card')
    const authCard = cards.find(c => c.textContent?.includes('auth system'))!
    fireEvent.click(authCard)

    await waitFor(() => {
      expect(screen.getByTestId('acceptance-criteria')).toBeInTheDocument()
    })

    // Acceptance criteria parsed from body
    expect(screen.getByText('sign in flow')).toBeInTheDocument()
    expect(screen.getByText('sign out flow')).toBeInTheDocument()
  })

  it('shows Build it button for ready specs and no Promote or Break into Tasks', async () => {
    // Verify button was removed in a later refactor.
    renderSpecs()

    await waitFor(() => {
      expect(screen.getByText('auth system')).toBeInTheDocument()
    })

    // Expand auth system (status: "spec" normalized to "ready")
    const cards = screen.getAllByTestId('spec-card')
    const authCard = cards.find(c => c.textContent?.includes('auth system'))!
    fireEvent.click(authCard)

    await waitFor(() => {
      expect(screen.getByTestId('spec-detail')).toBeInTheDocument()
    })

    expect(screen.getByText('Build it')).toBeInTheDocument()
    // Wave 2: Break into Tasks and Promote to Spec are gone from Ready.
    expect(screen.queryByText('Break into Tasks')).not.toBeInTheDocument()
    expect(screen.queryByText('Promote to Spec')).not.toBeInTheDocument()
    expect(screen.getByTestId('unlock-spec-button')).toBeInTheDocument()
  })

  it('shows Build it button for in-progress specs', async () => {
    // Verify button was removed in a later refactor.
    renderSpecs()

    await waitFor(() => {
      expect(screen.getByText('dashboard redesign')).toBeInTheDocument()
    })

    // Expand dashboard redesign (status: "in-progress")
    const cards = screen.getAllByTestId('spec-card')
    const dashCard = cards.find(c => c.textContent?.includes('dashboard redesign'))!
    fireEvent.click(dashCard)

    await waitFor(() => {
      expect(screen.getByTestId('spec-detail')).toBeInTheDocument()
    })

    expect(screen.getByText('Build it')).toBeInTheDocument()
  })

  it('complete specs do not show Build it button', async () => {
    // Verify button was removed in a later refactor. Complete specs
    // now render no action button at all.
    renderSpecs()
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalledWith('/specs'))
    // Done specs live behind the Completed specs button on the Specs tab (→2624).
    switchToSpecsTab()
    fireEvent.click(screen.getByTestId('show-history-button'))
    await waitFor(() => {
      expect(screen.getByText('settings page')).toBeInTheDocument()
    })

    // Expand settings page (status: "complete")
    const cards = screen.getAllByTestId('spec-card')
    const settingsCard = cards.find(c => c.textContent?.includes('settings page'))!
    fireEvent.click(settingsCard)

    await waitFor(() => {
      expect(screen.getByTestId('spec-detail')).toBeInTheDocument()
    })

    // Should NOT have Build it for complete specs
    expect(screen.queryByText('Build it')).not.toBeInTheDocument()
  })

  it('draft card has Promote to Spec button in expanded view', async () => {
    renderSpecs()
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalledWith('/specs'))
    switchToSpecsTab()
    fireEvent.click(screen.getByTestId('stage-filter-all'))
    await waitFor(() => {
      expect(screen.getByText('onboarding flow')).toBeInTheDocument()
    })

    // Expand draft
    const cards = screen.getAllByTestId('spec-card')
    const draftCard = cards.find(c => c.textContent?.includes('onboarding flow'))!
    fireEvent.click(draftCard)

    await waitFor(() => {
      expect(screen.getByTestId('spec-detail')).toBeInTheDocument()
    })

    expect(screen.getByText('Promote to Spec')).toBeInTheDocument()
  })

  it('Promote to Spec calls POST /specs/promote', async () => {
    renderSpecs()
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalledWith('/specs'))
    switchToSpecsTab()
    fireEvent.click(screen.getByTestId('stage-filter-all'))
    await waitFor(() => {
      expect(screen.getByText('onboarding flow')).toBeInTheDocument()
    })

    // Expand draft
    const cards = screen.getAllByTestId('spec-card')
    const draftCard = cards.find(c => c.textContent?.includes('onboarding flow'))!
    fireEvent.click(draftCard)

    await waitFor(() => {
      expect(screen.getByText('Promote to Spec')).toBeInTheDocument()
    })

    fireEvent.click(screen.getByText('Promote to Spec'))

    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith('/specs/promote', {
        path: 'docs/draft/onboarding-flow.md',
      })
    })
  })

  // Regression: a draft without any "- [ ]" checklist items must not be
  // promotable. Clicking would produce a predictable "Make sure it has
  // acceptance criteria" error, which is bad UX. The button is disabled
  // with a tooltip explaining what the user is waiting for.
  it('Promote to Spec is disabled when a draft has no acceptance criteria', async () => {
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') {
        return Promise.resolve({
          docs: [
            {
              path: 'docs/draft/no-ac.md',
              filename: 'no-ac.md',
              title: 'no ac draft',
              status: 'draft',
              created_at: '2026-04-01T00:00:00Z',
              promoted_at: '',
              body: 'Still generating acceptance criteria, so no checkboxes yet.',
            },
          ],
        })
      }
      if (path === '/specs/templates') return Promise.resolve({ templates: [] })
      if (path.includes('/tasks')) return Promise.resolve({ tasks: [] })
      return Promise.resolve({})
    })

    renderSpecs()
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalledWith('/specs'))
    switchToSpecsTab()
    fireEvent.click(screen.getByTestId('stage-filter-all'))
    await waitFor(() => {
      expect(screen.getByText('no ac draft')).toBeInTheDocument()
    })

    const cards = screen.getAllByTestId('spec-card')
    const draftCard = cards.find(c => c.textContent?.includes('no ac draft'))!
    fireEvent.click(draftCard)

    const promoteBtn = await screen.findByTestId('promote-button')
    expect(promoteBtn).toBeDisabled()
    expect(promoteBtn).toHaveAttribute(
      'title',
      expect.stringMatching(/Waiting for acceptance criteria/i) as unknown as string
    )
    // Clicking the disabled button must not fire the promote request.
    fireEvent.click(promoteBtn)
    expect(mockedApiPost).not.toHaveBeenCalledWith(
      '/specs/promote',
      expect.anything()
    )
  })

  // Regression: once acceptance criteria appear in the draft body, the
  // Promote to Spec button must become clickable. This asserts the
  // fallback that parses "- [ ]" lines out of the body works before the
  // server has populated acceptance_criteria.
  it('Promote to Spec is enabled once at least one "- [ ]" line exists', async () => {
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') {
        return Promise.resolve({
          docs: [
            {
              path: 'docs/draft/has-ac.md',
              filename: 'has-ac.md',
              title: 'has ac draft',
              status: 'draft',
              created_at: '2026-04-01T00:00:00Z',
              promoted_at: '',
              body: 'Do the thing.\n\n- [ ] first acceptance criterion',
            },
          ],
        })
      }
      if (path === '/specs/templates') return Promise.resolve({ templates: [] })
      if (path.includes('/tasks')) return Promise.resolve({ tasks: [] })
      return Promise.resolve({})
    })

    renderSpecs()
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalledWith('/specs'))
    switchToSpecsTab()
    fireEvent.click(screen.getByTestId('stage-filter-all'))
    await waitFor(() => {
      expect(screen.getByText('has ac draft')).toBeInTheDocument()
    })

    const cards = screen.getAllByTestId('spec-card')
    const draftCard = cards.find(c => c.textContent?.includes('has ac draft'))!
    fireEvent.click(draftCard)

    const promoteBtn = await screen.findByTestId('promote-button')
    expect(promoteBtn).not.toBeDisabled()
  })

  // Regression(→1598): a draft with no AC must show a plain "No acceptance
  // criteria yet" message, NOT a spinning "Generating..." indicator.
  // The old spinner was a static conditional with no backing fetch; it lied
  // to the user and never resolved.
  it('shows no-criteria message (not a spinner) for a draft with no acceptance criteria', async () => {
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') {
        return Promise.resolve({
          docs: [
            {
              path: 'docs/draft/empty-draft.md',
              filename: 'empty-draft.md',
              title: 'empty draft',
              status: 'draft',
              created_at: '2026-04-01T00:00:00Z',
              promoted_at: '',
              body: '',
            },
          ],
        })
      }
      if (path === '/specs/templates') return Promise.resolve({ templates: [] })
      if (path.includes('/tasks')) return Promise.resolve({ tasks: [] })
      return Promise.resolve({})
    })

    renderSpecs()
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalledWith('/specs'))
    switchToSpecsTab()
    fireEvent.click(screen.getByTestId('stage-filter-all'))
    await waitFor(() => expect(screen.getByText('empty draft')).toBeInTheDocument())

    const cards = screen.getAllByTestId('spec-card')
    const draftCard = cards.find(c => c.textContent?.includes('empty draft'))!
    fireEvent.click(draftCard)

    await waitFor(() => expect(screen.getByTestId('no-criteria-indicator')).toBeInTheDocument())
    expect(screen.queryByText(/Generating acceptance criteria/i)).not.toBeInTheDocument()
    expect(screen.queryByTestId('generating-criteria-indicator')).not.toBeInTheDocument()
  })

  // Obsolete: the Verify button was removed. Previously this test checked
  // that Verify was disabled on a ready spec with zero linked tasks.

  // Wave 2: "Break into Tasks" button is removed from Ready. Decompose
  // happens automatically inside /specs/{path}/build, so the UI only
  // exposes the one-click "Build it" action. The decompose endpoint is
  // still exported by the backend for compat, but the frontend does not
  // call it directly anymore.

  it('Build This calls POST /specs/{encodedPath}/build', async () => {
    mockedApiPost.mockResolvedValue({ agents: ['agent-1'], message: 'Build started' })

    renderSpecs()

    await waitFor(() => {
      expect(screen.getByText('auth system')).toBeInTheDocument()
    })

    // Expand ready spec
    const cards = screen.getAllByTestId('spec-card')
    const authCard = cards.find(c => c.textContent?.includes('auth system'))!
    fireEvent.click(authCard)

    await waitFor(() => {
      expect(screen.getByText('Build it')).toBeInTheDocument()
    })

    fireEvent.click(screen.getByText('Build it'))

    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith(
        `/specs/${encodeURIComponent('docs/spec/auth-system.md')}/build`
      )
    })
  })

  it('Wave 2: Ready plan shows Build it but not Promote to Spec, and one click fires a single build request', async () => {
    // Build returns one agent so we can assert the status transition.
    mockedApiPost.mockResolvedValue({ agents: ['spec-auth-1'], message: 'Spawned 1 agent.' })
    // After the build call resolves, the second /specs fetch should
    // return the plan in in-progress state so the UI reflects the new
    // lifecycle stage. Each API instance in the test mocks differs by
    // call count.
    let specsCallCount = 0
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') {
        specsCallCount += 1
        if (specsCallCount === 1) {
          return Promise.resolve(mockDocsResponse)
        }
        // After Build it, auth system is in-progress.
        return Promise.resolve({
          docs: mockDocsResponse.docs.map((d) =>
            d.path === 'docs/spec/auth-system.md'
              ? { ...d, status: 'in-progress', task_summary: { total: 1, open: 1, closed: 0 } }
              : d
          ),
        })
      }
      if (path.includes('/tasks')) return Promise.resolve({ tasks: [] })
      if (path.includes('spawn-preflight')) return Promise.resolve({ conflicts: [] })
      return Promise.resolve({})
    })

    renderSpecs()
    await waitFor(() => {
      expect(screen.getByText('auth system')).toBeInTheDocument()
    })

    const cards = screen.getAllByTestId('spec-card')
    const authCard = cards.find((c) => c.textContent?.includes('auth system'))!
    fireEvent.click(authCard)

    await waitFor(() => {
      expect(screen.getByTestId('spec-detail')).toBeInTheDocument()
    })

    // Ready plan must show Build it and must NOT show Promote to Spec
    // or Break into Tasks. Unlock and edit must be visible for demote.
    expect(screen.getByText('Build it')).toBeInTheDocument()
    expect(screen.queryByText('Promote to Spec')).not.toBeInTheDocument()
    expect(screen.queryByText('Break into Tasks')).not.toBeInTheDocument()
    expect(screen.getByTestId('unlock-spec-button')).toBeInTheDocument()

    // One click must fire exactly one POST to /specs/.../build.
    const postCallsBefore = mockedApiPost.mock.calls.length
    fireEvent.click(screen.getByText('Build it'))

    await waitFor(() => {
      const buildCalls = mockedApiPost.mock.calls.filter(
        (c) => typeof c[0] === 'string' && c[0].endsWith('/build')
      )
      expect(buildCalls.length).toBe(1)
    })
    // No stray decompose or promote calls slipped in.
    const decomposeCalls = mockedApiPost.mock.calls.filter(
      (c) => c[0] === '/specs/decompose'
    )
    const promoteCalls = mockedApiPost.mock.calls.filter(
      (c) => c[0] === '/specs/promote'
    )
    expect(decomposeCalls.length).toBe(0)
    expect(promoteCalls.length).toBe(0)
    // Build fired exactly one new POST on top of the baseline.
    expect(mockedApiPost.mock.calls.length).toBe(postCallsBefore + 1)

  })

  it('Wave 2: Unlock and edit calls POST /specs/{encodedPath}/unlock', async () => {
    mockedApiPost.mockResolvedValue({ result: 'docs/draft/auth-system.md', path: 'docs/draft/auth-system.md' })

    renderSpecs()

    await waitFor(() => {
      expect(screen.getByText('auth system')).toBeInTheDocument()
    })

    const cards = screen.getAllByTestId('spec-card')
    const authCard = cards.find((c) => c.textContent?.includes('auth system'))!
    fireEvent.click(authCard)

    await waitFor(() => {
      expect(screen.getByTestId('unlock-spec-button')).toBeInTheDocument()
    })

    fireEvent.click(screen.getByTestId('unlock-spec-button'))

    await waitFor(() => {
      const unlockCalls = mockedApiPost.mock.calls.filter(
        (c) => typeof c[0] === 'string' && c[0].endsWith('/unlock')
      )
      expect(unlockCalls.length).toBe(1)
      expect(unlockCalls[0][0]).toBe(
        `/specs/${'docs/spec/auth-system.md'.split('/').map(encodeURIComponent).join('/')}/unlock`
      )
    })
  })

  it('Build This renders returned agent names and links to Agents', async () => {
    mockedApiPost.mockResolvedValue({
      agents: ['spec-auth-01', 'spec-auth-02', 'spec-auth-03'],
      message: 'Spawned 3 agents to build this spec. Watch the Agents tab.',
    })
    // After a successful build, the real backend flips the spec's
    // status to "in-progress" and the UI auto-switches to the Building
    // tab. Mirror that here so the spec remains visible under the new
    // tab filter.
    let specsCallCount = 0
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') {
        specsCallCount += 1
        if (specsCallCount === 1) return Promise.resolve(mockDocsResponse)
        return Promise.resolve({
          docs: mockDocsResponse.docs.map((d) =>
            d.path === 'docs/spec/auth-system.md'
              ? { ...d, status: 'in-progress' }
              : d
          ),
        })
      }
      if (path === '/specs/templates') return Promise.resolve({ templates: [] })
      if (path.includes('/tasks')) return Promise.resolve({ tasks: [] })
      if (path.includes('spawn-preflight')) return Promise.resolve({ conflicts: [] })
      return Promise.resolve({})
    })

    renderSpecs()

    await waitFor(() => {
      expect(screen.getByText('auth system')).toBeInTheDocument()
    })

    const cards = screen.getAllByTestId('spec-card')
    const authCard = cards.find(c => c.textContent?.includes('auth system'))!
    fireEvent.click(authCard)

    await waitFor(() => {
      expect(screen.getByText('Build it')).toBeInTheDocument()
    })

    fireEvent.click(screen.getByText('Build it'))

    await waitFor(() => {
      expect(screen.getByTestId('build-result')).toBeInTheDocument()
    })

    const names = screen.getAllByTestId('build-agent-name').map(el => el.textContent)
    expect(names).toEqual(['spec-auth-01', 'spec-auth-02', 'spec-auth-03'])
    expect(screen.getByTestId('build-agents-link')).toBeInTheDocument()
  })

  it('Build It shows no-ACs info card when spec has no unchecked acceptance criteria', async () => {
    mockedApiPost.mockResolvedValue({
      agents: [],
      message: 'This plan has no unchecked acceptance criteria. Add at least one, then click Build.',
      has_unchecked_acs: false,
    })

    renderSpecs()

    await waitFor(() => {
      expect(screen.getByText('auth system')).toBeInTheDocument()
    })

    const cards = screen.getAllByTestId('spec-card')
    const authCard = cards.find(c => c.textContent?.includes('auth system'))!
    fireEvent.click(authCard)

    await waitFor(() => {
      expect(screen.getByText('Build it')).toBeInTheDocument()
    })

    fireEvent.click(screen.getByText('Build it'))

    await waitFor(() => {
      expect(screen.getByTestId('build-no-acs-info')).toBeInTheDocument()
    })
    expect(screen.queryByTestId('build-agent-name')).not.toBeInTheDocument()
    // The info card must be muted (slate), never red.
    const card = screen.getByTestId('build-no-acs-info')
    expect(card.className).not.toContain('red')
    expect(card.className).toContain('slate')
  })

  // Obsolete: the Verify button was removed. Previously this test
  // confirmed clicking Verify posted to /specs/{path}/verify.


  it('shows empty state when no specs exist', async () => {
    mockedApiGet.mockResolvedValue({ docs: [] })

    renderSpecs()

    await waitFor(() => {
      expect(screen.getByTestId('empty-state')).toBeInTheDocument()
      expect(screen.getByText('No specs yet')).toBeInTheDocument()
      expect(screen.getByText('Create a draft to start planning.')).toBeInTheDocument()
    })
  })

  it('tabs filter by status', async () => {
    renderSpecs()
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalledWith('/specs'))

    // Default "all" filter shows every spec that is not done; done specs
    // live behind the history button (→2624)
    await waitFor(() => expect(screen.getByText('auth system')).toBeInTheDocument())
    expect(screen.getByText('dashboard redesign')).toBeInTheDocument()
    expect(screen.getByText('onboarding flow')).toBeInTheDocument()
    expect(screen.queryByText('settings page')).not.toBeInTheDocument()

    // Switch to Specs tab for stage pills, then click Draft stage pill
    switchToSpecsTab()
    fireEvent.click(screen.getByTestId('stage-filter-draft'))
    await waitFor(() => expect(screen.getByText('onboarding flow')).toBeInTheDocument())
    expect(screen.queryByText('auth system')).not.toBeInTheDocument()
    expect(screen.queryByText('dashboard redesign')).not.toBeInTheDocument()

    // Click Ready stage pill
    fireEvent.click(screen.getByTestId('stage-filter-ready'))
    await waitFor(() => expect(screen.getByText('auth system')).toBeInTheDocument())
    expect(screen.queryByText('onboarding flow')).not.toBeInTheDocument()

    // Click In Progress stage pill
    fireEvent.click(screen.getByTestId('stage-filter-in_progress'))
    await waitFor(() => expect(screen.getByText('dashboard redesign')).toBeInTheDocument())
    expect(screen.queryByText('auth system')).not.toBeInTheDocument()

    // Click All stage pill: still no done specs (→2624)
    fireEvent.click(screen.getByTestId('stage-filter-all'))
    await waitFor(() => expect(screen.getByText('onboarding flow')).toBeInTheDocument())
    expect(screen.getByText('auth system')).toBeInTheDocument()
    expect(screen.getByText('dashboard redesign')).toBeInTheDocument()
    expect(screen.queryByText('settings page')).not.toBeInTheDocument()
  })

  it('handles API error on initial load gracefully', async () => {
    mockedApiGet.mockRejectedValue(new Error('Network error'))

    renderSpecs()

    await waitFor(() => {
      expect(mockedApiGet).toHaveBeenCalledWith('/specs')
    })

    // Page title should still be visible
    expect(screen.getAllByRole('heading', { name: 'Plans' }).length).toBeGreaterThan(0)
  })

  it('shows promote error about acceptance criteria', async () => {
    mockedApiPost.mockRejectedValueOnce(new Error('Draft must contain at least one unchecked checkbox'))

    renderSpecs()
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalledWith('/specs'))
    switchToSpecsTab()
    fireEvent.click(screen.getByTestId('stage-filter-all'))
    await waitFor(() => {
      expect(screen.getByText('onboarding flow')).toBeInTheDocument()
    })

    // Expand draft and click promote
    const cards = screen.getAllByTestId('spec-card')
    const draftCard = cards.find(c => c.textContent?.includes('onboarding flow'))!
    fireEvent.click(draftCard)

    await waitFor(() => {
      expect(screen.getByText('Promote to Spec')).toBeInTheDocument()
    })

    fireEvent.click(screen.getByText('Promote to Spec'))

    await waitFor(() => {
      expect(
        screen.getByText('This draft needs at least one checklist item (acceptance criteria) before it can be promoted.')
      ).toBeInTheDocument()
    })
  })

  it('collapses detail view on second click', async () => {
    renderSpecs()

    await waitFor(() => {
      expect(screen.getByText('auth system')).toBeInTheDocument()
    })

    const cards = screen.getAllByTestId('spec-card')
    const authCard = cards.find(c => c.textContent?.includes('auth system'))!

    // Expand
    fireEvent.click(authCard)
    await waitFor(() => {
      expect(screen.getByTestId('spec-detail')).toBeInTheDocument()
    })

    // Collapse
    fireEvent.click(authCard)
    await waitFor(() => {
      expect(screen.queryByTestId('spec-detail')).not.toBeInTheDocument()
    })
  })

  async function pressBuild() {
    renderSpecs()
    await screen.findByText('auth system')
    fireEvent.click(screen.getAllByTestId('spec-card').find(c => c.textContent?.includes('auth system'))!)
    fireEvent.click(await screen.findByText('Build it'))
  }

  it('says a plan is already being built instead of claiming to start it', async () => {
    mockedApiPost.mockResolvedValue({
      agents: ['agent-1'], message: 'This plan is already being built.', already_building: true,
    })
    await pressBuild()
    expect(await screen.findByText('This plan is already being built.')).toBeInTheDocument()
    expect(screen.queryByText(/Started 1 agent/)).not.toBeInTheDocument()
  })

  it('asks before starting again when the last build is unclear', async () => {
    mockedApiPost.mockResolvedValue({ agents: [], message: 'Check the Agents tab first.', needs_check: true })
    await pressBuild()
    expect(await screen.findByText('Check the Agents tab first.')).toBeInTheDocument()
    expect(mockedApiPost).toHaveBeenCalledTimes(1)

    mockedApiPost.mockResolvedValue({ agents: ['agent-2'], message: 'ok' })
    fireEvent.click(screen.getByRole('button', { name: 'Start again' }))
    await waitFor(() => expect(mockedApiPost).toHaveBeenLastCalledWith(
      `/specs/${encodeURIComponent('docs/spec/auth-system.md')}/build?start_again=true`
    ))
  })

  it('explains when a damaged file is why nothing can start', async () => {
    mockedApiPost.mockRejectedValueOnce(
      new ApiError(503, JSON.stringify({ detail: 'start_records.json was damaged.' }))
    )
    await pressBuild()
    expect(await screen.findByText('start_records.json was damaged.')).toBeInTheDocument()
  })

  it('shows error when Build This fails', async () => {
    mockedApiPost.mockRejectedValueOnce(new Error('Not implemented'))

    renderSpecs()

    await waitFor(() => {
      expect(screen.getByText('auth system')).toBeInTheDocument()
    })

    // Expand and click build
    const cards = screen.getAllByTestId('spec-card')
    const authCard = cards.find(c => c.textContent?.includes('auth system'))!
    fireEvent.click(authCard)

    await waitFor(() => {
      expect(screen.getByText('Build it')).toBeInTheDocument()
    })

    fireEvent.click(screen.getByText('Build it'))

    await waitFor(() => {
      expect(screen.getByText('Could not start build. The backend may not support this yet.')).toBeInTheDocument()
    })
  })

  // Obsolete: the Verify button was removed. Previously this test
  // confirmed a failure message appeared when the verify POST failed.

  it('deletes a spec without a confirm dialog and offers an Undo toast', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm')
    const mockedApiDelete = vi.mocked(api.delete)

    renderSpecs()

    await waitFor(() => {
      expect(screen.getByText('auth system')).toBeInTheDocument()
    })

    // Open the overflow menu on the auth system card and click Delete.
    const specCards = screen.getAllByTestId('spec-card')
    const authCard = specCards.find((c) => c.textContent?.includes('auth system'))!
    openSpecOverflow(authCard)
    const deleteBtn = screen.getByTestId('delete-spec-button')
    fireEvent.click(deleteBtn)

    expect(confirmSpy).not.toHaveBeenCalled()
    expect(mockedApiDelete).not.toHaveBeenCalled()
    expect(screen.getByTestId('undo-delete-spec-toast')).toBeInTheDocument()
    expect(screen.queryByText('auth system')).not.toBeInTheDocument()

    fireEvent.click(screen.getByTestId('undo-delete-spec-button'))
    expect(mockedApiDelete).not.toHaveBeenCalled()
    expect(screen.queryByTestId('undo-delete-spec-toast')).not.toBeInTheDocument()

    confirmSpy.mockRestore()
  })

  it('rename: pencil icon shows input, Enter saves via PATCH /title', async () => {
    const mockedApiPatch = vi.mocked(api.patch)
    mockedApiPatch.mockResolvedValue({ ok: true, title: 'auth system v2' })

    renderSpecs()

    await waitFor(() => {
      expect(screen.getByText('auth system')).toBeInTheDocument()
    })

    // Open the overflow menu on the auth system card and click Rename.
    const specCards = screen.getAllByTestId('spec-card')
    const authCard = specCards.find((c) => c.textContent?.includes('auth system'))!
    openSpecOverflow(authCard)
    const renameBtn = screen.getByTestId('rename-spec-button')
    fireEvent.click(renameBtn)

    // Input should appear with current title.
    const input = await screen.findByTestId('rename-spec-input')
    expect(input).toBeInTheDocument()
    expect((input as HTMLInputElement).value).toBe('auth system')

    // Type new name and press Enter.
    fireEvent.change(input, { target: { value: 'auth system v2' } })
    fireEvent.keyDown(input, { key: 'Enter' })

    await waitFor(() => {
      expect(mockedApiPatch).toHaveBeenCalledWith(
        '/specs/docs/spec/auth-system.md/title',
        { title: 'auth system v2' }
      )
    })

    // Title updates in the UI.
    await waitFor(() => {
      expect(screen.getByText('auth system v2')).toBeInTheDocument()
    })
    expect(screen.queryByTestId('rename-spec-input')).not.toBeInTheDocument()
  })

  it('rename: Escape cancels without saving', async () => {
    const mockedApiPatch = vi.mocked(api.patch)

    renderSpecs()

    await waitFor(() => {
      expect(screen.getByText('auth system')).toBeInTheDocument()
    })

    const specCards = screen.getAllByTestId('spec-card')
    const authCard = specCards.find((c) => c.textContent?.includes('auth system'))!
    openSpecOverflow(authCard)
    const renameBtn = screen.getByTestId('rename-spec-button')
    fireEvent.click(renameBtn)

    const input = await screen.findByTestId('rename-spec-input')
    fireEvent.change(input, { target: { value: 'something else' } })
    fireEvent.keyDown(input, { key: 'Escape' })

    expect(mockedApiPatch).not.toHaveBeenCalledWith(
      expect.stringContaining('/title'),
      expect.anything()
    )
    expect(screen.queryByTestId('rename-spec-input')).not.toBeInTheDocument()
    expect(screen.getByText('auth system')).toBeInTheDocument()
  })

  it('encodes path segments individually so FastAPI :path converter still matches', async () => {
    const mockedApiDelete = vi.mocked(api.delete)
    mockedApiDelete.mockResolvedValue({})

    renderSpecs()

    await waitFor(() => {
      expect(screen.getByText('auth system')).toBeInTheDocument()
    })
    const specCards = screen.getAllByTestId('spec-card')
    const authCard = specCards.find((c) => c.textContent?.includes('auth system'))!
    openSpecOverflow(authCard)
    const deleteBtn = screen.getByTestId('delete-spec-button')

    vi.useFakeTimers()
    try {
      fireEvent.click(deleteBtn)
      await vi.advanceTimersByTimeAsync(5100)
      expect(mockedApiDelete).toHaveBeenCalledWith('/specs/docs/spec/auth-system.md')
    } finally {
      vi.useRealTimers()
    }
  })

  it('empty state uses EmptyState primitive when no specs exist', async () => {
    mockedApiGet.mockResolvedValue({ docs: [] })

    renderSpecs()

    await waitFor(() => {
      const emptyState = screen.getByTestId('empty-state')
      expect(emptyState).toBeInTheDocument()
    })
  })

  it('New Draft button uses Button primitive', async () => {
    renderSpecs()

    await waitFor(() => {
      expect(mockedApiGet).toHaveBeenCalledWith('/specs')
    })

    const btn = screen.getByRole('button', { name: 'New Spec' })
    expect(btn).toBeInTheDocument()
    // Button primitive includes font-medium class
    expect(btn).toHaveClass('font-medium')
  })


  // Wave 2: decompose no longer has its own UI. The "decompose success
  // toast" path still exists internally (handleDecompose) but is never
  // reached from user action now that the Ready state hides Break into
  // Tasks. The backend one-click build handles decompose implicitly.

  // Obsolete: the Verify button was removed. Previously this test
  // confirmed the button carried a descriptive tooltip.

  it('Build shows spinner per open task with the assigned agent name', async () => {
    // Build returns two agents.
    mockedApiPost.mockResolvedValueOnce({
      agents: ['spec-auth-001', 'spec-auth-002'],
      message: 'Spawned 2 agents to build this spec.',
    })
    // The tasks endpoint returns two open tasks, each assigned to an agent.
    // Second /specs fetch flips auth-system to in-progress so it stays
    // visible once the UI auto-switches to the Building tab.
    let specsCallCount = 0
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') {
        specsCallCount += 1
        if (specsCallCount === 1) return Promise.resolve(mockDocsResponse)
        return Promise.resolve({
          docs: mockDocsResponse.docs.map((d) =>
            d.path === 'docs/spec/auth-system.md'
              ? { ...d, status: 'in-progress' }
              : d
          ),
        })
      }
      if (path.endsWith('/tasks')) {
        return Promise.resolve({
          tasks: [
            { id: '001', title: 'sign in flow', status: 'open', assigned_agent: 'spec-auth-001' },
            { id: '002', title: 'sign out flow', status: 'open', assigned_agent: 'spec-auth-002' },
          ],
        })
      }
      if (path.includes('spawn-preflight')) return Promise.resolve({ conflicts: [] })
      return Promise.resolve({})
    })

    renderSpecs()

    await waitFor(() => {
      expect(screen.getByText('auth system')).toBeInTheDocument()
    })

    const cards = screen.getAllByTestId('spec-card')
    const authCard = cards.find((c) => c.textContent?.includes('auth system'))!
    fireEvent.click(authCard)

    await waitFor(() => {
      expect(screen.getByText('Build it')).toBeInTheDocument()
    })

    fireEvent.click(screen.getByText('Build it'))

    await waitFor(() => {
      expect(screen.getAllByTestId('task-building-spinner').length).toBe(2)
    })
    expect(screen.getAllByTestId('task-building-label').length).toBe(2)
    const agentLinks = screen.getAllByTestId('task-agent-link')
    expect(agentLinks.map((a) => a.textContent)).toEqual(['spec-auth-001', 'spec-auth-002'])
    expect(screen.getByTestId('build-progress-count').textContent).toContain('0/2 built')
  })

  it('Build polls task status every 2 seconds and flips to checkmark on close', async () => {
    mockedApiPost.mockResolvedValueOnce({
      agents: ['spec-auth-001'],
      message: 'Spawned 1 agent.',
    })

    let taskStatus: 'open' | 'closed' = 'open'
    // Second /specs fetch flips auth-system to in-progress so it
    // stays visible once the UI auto-switches to the Building tab.
    let specsCallCount = 0
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') {
        specsCallCount += 1
        if (specsCallCount === 1) return Promise.resolve(mockDocsResponse)
        return Promise.resolve({
          docs: mockDocsResponse.docs.map((d) =>
            d.path === 'docs/spec/auth-system.md'
              ? { ...d, status: 'in-progress' }
              : d
          ),
        })
      }
      if (path.endsWith('/tasks')) {
        return Promise.resolve({
          tasks: [
            {
              id: '001',
              title: 'sign in flow',
              status: taskStatus,
              assigned_agent: 'spec-auth-001',
            },
          ],
        })
      }
      if (path.includes('spawn-preflight')) return Promise.resolve({ conflicts: [] })
      return Promise.resolve({})
    })

    renderSpecs()
    await waitFor(() => {
      expect(screen.getByText('auth system')).toBeInTheDocument()
    })

    const cards = screen.getAllByTestId('spec-card')
    const authCard = cards.find((c) => c.textContent?.includes('auth system'))!
    fireEvent.click(authCard)

    await waitFor(() => {
      expect(screen.getByText('Build it')).toBeInTheDocument()
    })

    fireEvent.click(screen.getByText('Build it'))

    // First render after Build: spinner is up for the open task.
    await waitFor(() => {
      expect(screen.getByTestId('task-building-spinner')).toBeInTheDocument()
    })

    // Flip the backing state and wait for a poll cycle. Polling runs
    // every 2 seconds; real timers give us a clean end-to-end check.
    taskStatus = 'closed'
    await waitFor(
      () => {
        expect(screen.getByTestId('task-done-check')).toBeInTheDocument()
      },
      { timeout: 4000, interval: 200 }
    )
    expect(screen.queryByTestId('task-building-spinner')).not.toBeInTheDocument()
    // Agent name is rendered with "by: ..." prefix once done.
    expect(screen.getByTestId('task-agent-link').textContent).toContain(
      'by: spec-auth-001'
    )
  })

  it('agent chip in a task row links to the Agents tab with the agent name', async () => {
    mockedApiPost.mockResolvedValueOnce({
      agents: ['spec-auth-42'],
      message: 'Spawned 1 agent.',
    })
    // Second /specs fetch flips auth-system to in-progress so it
    // stays visible once the UI auto-switches to the Building tab.
    let specsCallCount = 0
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') {
        specsCallCount += 1
        if (specsCallCount === 1) return Promise.resolve(mockDocsResponse)
        return Promise.resolve({
          docs: mockDocsResponse.docs.map((d) =>
            d.path === 'docs/spec/auth-system.md'
              ? { ...d, status: 'in-progress' }
              : d
          ),
        })
      }
      if (path.endsWith('/tasks')) {
        return Promise.resolve({
          tasks: [
            {
              id: '042',
              title: 'sign in flow',
              status: 'open',
              assigned_agent: 'spec-auth-42',
            },
          ],
        })
      }
      if (path.includes('spawn-preflight')) return Promise.resolve({ conflicts: [] })
      return Promise.resolve({})
    })

    renderSpecs()
    await waitFor(() => {
      expect(screen.getByText('auth system')).toBeInTheDocument()
    })
    const cards = screen.getAllByTestId('spec-card')
    const authCard = cards.find((c) => c.textContent?.includes('auth system'))!
    fireEvent.click(authCard)

    await waitFor(() => {
      expect(screen.getByText('Build it')).toBeInTheDocument()
    })
    fireEvent.click(screen.getByText('Build it'))

    await waitFor(() => {
      expect(screen.getByTestId('task-agent-link')).toBeInTheDocument()
    })
    // The link is a button; clicking it should route to /agents with
    // the agent name as a query param so the Agents tab can highlight
    // the matching transcript.
    const link = screen.getByTestId('task-agent-link')
    expect(link.tagName).toBe('BUTTON')
    expect(link.getAttribute('title')).toContain('spec-auth-42')
  })

  it('Plans page shows the Start from a template grid and clicking a template creates a ready plan', async () => {
    const templates = [
      {
        id: 'new-feature',
        name: 'New Feature',
        description: 'Scope, build, and verify a new user-facing feature end to end.',
        icon: 'auto_awesome',
        goal_markdown: 'body',
        acceptance_criteria: ['ac1', 'ac2'],
        tasks: ['Design the feature', 'Build and verify'],
      },
      {
        id: 'bug-fix',
        name: 'Bug Fix',
        description: 'Reproduce a bug, fix the root cause, and add a regression test.',
        icon: 'bug_report',
        goal_markdown: 'body',
        acceptance_criteria: ['ac1'],
        tasks: ['Reproduce and fix'],
        user_inputs: [
          {
            key: 'symptom',
            label: 'What is broken?',
            placeholder: 'Describe the failure',
            type: 'textarea',
            required: true,
          },
        ],
      },
    ]

    // Track fetch order: first /specs returns the seed list, second
    // returns the list with the new ready plan appended.
    let specsCallCount = 0
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs/templates') {
        return Promise.resolve({ templates })
      }
      if (path === '/specs') {
        specsCallCount += 1
        if (specsCallCount === 1) return Promise.resolve(mockDocsResponse)
        return Promise.resolve({
          docs: [
            ...mockDocsResponse.docs,
            {
              path: 'docs/spec/new-feature.md',
              filename: 'new-feature.md',
              title: 'New Feature',
              status: 'spec',
              created_at: '2026-04-17T00:00:00Z',
              promoted_at: '2026-04-17T00:00:00Z',
              body: 'body',
            },
          ],
        })
      }
      if (path.includes('/tasks')) return Promise.resolve({ tasks: [] })
      return Promise.resolve({})
    })

    mockedApiPost.mockResolvedValue({
      result: 'docs/spec/new-feature.md',
      status: 'ready',
      promoted_path: 'docs/spec/new-feature.md',
      template_id: 'new-feature',
    })

    renderSpecs()

    // Both template cards render in the grid.
    await waitFor(() => {
      expect(screen.getByTestId('plan-templates')).toBeInTheDocument()
    })
    expect(screen.getByTestId('plan-template-new-feature')).toBeInTheDocument()
    expect(screen.getByTestId('plan-template-bug-fix')).toBeInTheDocument()

    // Clicking a template card opens the details modal instead of
    // applying the template directly. The user can adjust the spec
    // name, add an optional note, and then click Create spec.
    fireEvent.click(screen.getByTestId('plan-template-new-feature'))

    await waitFor(() => {
      expect(screen.getByTestId('spec-template-details-modal')).toBeInTheDocument()
    })

    // Submit with the pre-filled spec name unchanged.
    fireEvent.click(screen.getByTestId('spec-template-apply'))

    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith('/specs/from-template', {
        template_id: 'new-feature',
        title: 'New Feature',
        note: '',
        kind: 'draft',
      })
    })

    // New spec appears in the list. Use getAllByText because the
    // template card also renders the text "New Feature".
    await waitFor(() => {
      const matches = screen.getAllByText('New Feature')
      // Expect at least two matches: the template card and the new spec row.
      expect(matches.length).toBeGreaterThanOrEqual(2)
    })

    // Also verify structured user_inputs are sent with the kind requested by the modal.
    fireEvent.click(screen.getByTestId('plan-template-bug-fix'))
    await waitFor(() => {
      expect(screen.getByPlaceholderText('Describe the failure')).toBeInTheDocument()
    })
    fireEvent.change(screen.getByPlaceholderText('Describe the failure'), {
      target: { value: 'Template saves as draft instead of spec' },
    })
    fireEvent.click(screen.getByTestId('spec-template-apply'))

    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith('/specs/from-template', {
        template_id: 'bug-fix',
        title: 'Bug Fix',
        note: '',
        kind: 'draft',
        inputs: {
          symptom: 'Template saves as draft instead of spec',
        },
      })
    })
  })

  // Wave 4 W6: acceptance criteria are status pills, not checkboxes.
  it('Ready plan renders AC items as status pills, not clickable checkboxes', async () => {
    renderSpecs()

    await waitFor(() => {
      expect(screen.getByText('auth system')).toBeInTheDocument()
    })

    const cards = screen.getAllByTestId('spec-card')
    const authCard = cards.find((c) => c.textContent?.includes('auth system'))!
    fireEvent.click(authCard)

    await waitFor(() => {
      expect(screen.getByTestId('acceptance-criteria')).toBeInTheDocument()
    })

    // No interactive checkboxes inside the AC list.
    const acList = screen.getByTestId('acceptance-criteria')
    expect(
      acList.querySelector('input[type="checkbox"]')
    ).toBeNull()

    // The list uses role="list" semantics.
    expect(acList.querySelector('ul[role="list"]')).not.toBeNull()

    // Each AC renders a status pill with a done or not-done state and
    // a tooltip explaining when it flips to green.
    const pills = screen.getAllByTestId('ac-status-pill')
    expect(pills.length).toBeGreaterThan(0)
    for (const pill of pills) {
      const state = pill.getAttribute('data-state')
      expect(state === 'done' || state === 'not-done').toBe(true)
      expect(pill.getAttribute('title')).toContain(
        'Acceptance criteria flip to green when Verify passes'
      )
    }

    // The pills are not buttons or inputs, so they are not clickable
    // in a way that would fire a PATCH.
    for (const pill of pills) {
      expect(pill.tagName).not.toBe('BUTTON')
      expect(pill.tagName).not.toBe('INPUT')
    }
  })

  // →2554: AC text is a flex child; without min-w-0 + break-words a long
  // unbroken token (pytest id, file path) forces the span past the card edge.
  it('AC text spans wrap long unbroken tokens inside the card →2554', async () => {
    renderSpecs()

    await waitFor(() => {
      expect(screen.getByText('auth system')).toBeInTheDocument()
    })

    const cards = screen.getAllByTestId('spec-card')
    const authCard = cards.find((c) => c.textContent?.includes('auth system'))!
    fireEvent.click(authCard)

    await waitFor(() => {
      expect(screen.getByTestId('acceptance-criteria')).toBeInTheDocument()
    })

    const pills = screen.getAllByTestId('ac-status-pill')
    expect(pills.length).toBeGreaterThan(0)
    for (const pill of pills) {
      const textSpan = pill.nextElementSibling as HTMLElement
      expect(textSpan).not.toBeNull()
      expect(textSpan.className).toContain('min-w-0')
      expect(textSpan.className).toContain('break-words')
    }
  })

  // Wave 4 F5: one Verify button regardless of plan status.
  // Obsolete: the Verify button was removed. Previously this test
  // confirmed exactly one Verify button rendered per plan card.

  // Delete is reachable by its accessible name directly (no overflow menu).
  it('Delete button is reachable by accessible name and triggers undo toast (no window.confirm)', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm')
    renderSpecs()

    await waitFor(() => {
      expect(screen.getByText('auth system')).toBeInTheDocument()
    })

    // Open the overflow menu on the auth system card and click Delete spec.
    const specCards = screen.getAllByTestId('spec-card')
    const authCard = specCards.find((c) => c.textContent?.includes('auth system'))!
    openSpecOverflow(authCard)
    const authDeleteBtn = screen.getByRole('menuitem', { name: 'Delete spec' })
    fireEvent.click(authDeleteBtn)

    // window.confirm was never called. The in-app Undo toast appears.
    expect(confirmSpy).not.toHaveBeenCalled()
    expect(screen.getByTestId('undo-delete-spec-toast')).toBeInTheDocument()
    confirmSpy.mockRestore()
  })

  // Wave 4 F7: displayStatus maps every backend status to a pretty name.
  it('displayStatus maps every backend status to a user-facing pretty name', () => {
    expect(displayStatus('draft')).toBe('Draft')
    expect(displayStatus('spec')).toBe('Ready')
    expect(displayStatus('ready')).toBe('Ready')
    expect(displayStatus('in-progress')).toBe('Building')
    expect(displayStatus('complete')).toBe('Done')
    // Unknown values fall back to Draft so the UI never renders raw
    // backend identifiers.
    expect(displayStatus('something-new')).toBe('Draft')
    expect(displayStatus('')).toBe('Draft')
  })
})


describe('Specs page real-time bus', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') return Promise.resolve(mockDocsResponse)
      if (path === '/specs/templates') return Promise.resolve({ templates: [] })
      if (path.includes('/tasks')) return Promise.resolve({ tasks: [] })
      if (path.includes('spawn-preflight')) return Promise.resolve({ conflicts: [] })
      return Promise.resolve({})
    })
  })

  it('refetches /specs when bumpSpecs fires', async () => {
    const { bumpSpecs, _resetSidebarBus } = await import('../lib/sidebarBus')
    _resetSidebarBus()
    renderSpecs()

    // Wait for the initial mount fetch.
    await waitFor(() => {
      expect(mockedApiGet).toHaveBeenCalledWith('/specs')
    })
    const initialCalls = mockedApiGet.mock.calls.filter(
      (c) => c[0] === '/specs'
    ).length

    // Fire the bus. The Specs page should refetch.
    bumpSpecs()

    await waitFor(() => {
      const after = mockedApiGet.mock.calls.filter(
        (c) => c[0] === '/specs'
      ).length
      expect(after).toBeGreaterThan(initialCalls)
    })
  })

  it('does not flash a just-deleted spec back into the list during the 5s undo window', async () => {
    // Regression: useUserActivity bumps the specs bus on every click /
    // keystroke (throttled to 1/s), which triggers an immediate
    // fetchDocs. Because the real DELETE is queued behind the 5s undo
    // timer, the server still has the spec on disk. Before the fix,
    // setDocs with the refetched list restored the just-removed spec
    // and it sat visible for ~5s, looking like "delete doesn't work".
    // The pendingDeleteSpecPathsRef guard filters it out until DELETE
    // resolves.
    const { bumpSpecs, _resetSidebarBus } = await import('../lib/sidebarBus')
    _resetSidebarBus()
    const mockedApiDelete = vi.mocked(api.delete)
    mockedApiDelete.mockResolvedValue({})

    renderSpecs()

    await waitFor(() => {
      expect(screen.getByText('auth system')).toBeInTheDocument()
    })

    const specCards = screen.getAllByTestId('spec-card')
    const authCard = specCards.find((c) => c.textContent?.includes('auth system'))!
    openSpecOverflow(authCard)
    const deleteBtn = screen.getByTestId('delete-spec-button')
    fireEvent.click(deleteBtn)

    // Optimistic removal: spec is gone from the list.
    expect(screen.queryByText('auth system')).not.toBeInTheDocument()

    // Simulate the user-activity hook firing bumpSpecs() mid-undo
    // window (e.g. Tori moves her mouse or clicks anywhere else).
    bumpSpecs()

    // Before the fix, the refetch returns the spec (file still on
    // disk) and setDocs restores it. After the fix, the pending-delete
    // path is filtered out.
    await waitFor(() => {
      const calls = mockedApiGet.mock.calls.filter((c) => c[0] === '/specs')
      expect(calls.length).toBeGreaterThan(1)
    })
    expect(screen.queryByText('auth system')).not.toBeInTheDocument()
    // DELETE has not fired yet: we're still inside the 5s undo window.
    expect(mockedApiDelete).not.toHaveBeenCalled()
  })

  // Layout regression: the spec list must render above the "Start from a
  // template" grid so returning users see their own plans first and only
  // scroll past them to start a new plan from a template.
  it('specs list renders above template grid', async () => {
    const templates = [
      {
        id: 'build-a-website',
        name: 'Build a Website',
        description: 'Plan, design, build, and review a new website end to end.',
        icon: 'web',
        goal_markdown: 'body',
        acceptance_criteria: ['ac1'],
        tasks: ['Write the PRD'],
      },
    ]

    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') return Promise.resolve(mockDocsResponse)
      if (path === '/specs/templates') return Promise.resolve({ templates })
      if (path.includes('/tasks')) return Promise.resolve({ tasks: [] })
      return Promise.resolve({})
    })

    renderSpecs()

    // Wait for both the ready spec and the template grid to mount.
    await waitFor(() => {
      expect(screen.getByText('auth system')).toBeInTheDocument()
    })
    await waitFor(() => {
      expect(screen.getByTestId('plan-templates')).toBeInTheDocument()
    })

    const cards = screen.getAllByTestId('spec-card')
    const authCard = cards.find((c) => c.textContent?.includes('auth system'))!
    const templatesGrid = screen.getByTestId('plan-templates')

    // compareDocumentPosition returns a bitmask. FOLLOWING (0x04) means
    // the arg node comes after the reference node in document order.
    const relation = authCard.compareDocumentPosition(templatesGrid)
    expect(relation & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  // Auto-switch: a successful Build it on a spec should move the user
  // to the In Progress tab so they land on the filtered list that contains
  // the plan they just built instead of staring at their old tab.
  it('Build it switches to In Progress tab on success', async () => {
    mockedApiPost.mockResolvedValue({
      agents: ['agent-a', 'agent-b'],
      message: 'Spawned 2 agents.',
    })

    renderSpecs()

    await waitFor(() => {
      expect(screen.getByText('auth system')).toBeInTheDocument()
    })

    // Switch to Specs tab; default stage filter is "all". Confirm the In Progress pill does NOT yet
    // have selected styling before Build fires.
    switchToSpecsTab()
    const inProgressTabBefore = screen.getByTestId('stage-filter-in_progress')
    expect(inProgressTabBefore.className).not.toContain('bg-blue-600')
    expect(inProgressTabBefore).toHaveAttribute('aria-pressed', 'false')

    // Expand the ready spec and click Build it.
    const cards = screen.getAllByTestId('spec-card')
    const authCard = cards.find((c) => c.textContent?.includes('auth system'))!
    fireEvent.click(authCard)

    await waitFor(() => {
      expect(screen.getByText('Build it')).toBeInTheDocument()
    })

    fireEvent.click(screen.getByText('Build it'))

    // After the build POST resolves with agents, the In Progress stage pill
    // should carry the selected styling.
    await waitFor(() => {
      const inProgressTab = screen.getByTestId('stage-filter-in_progress')
      expect(inProgressTab.className).toContain('bg-blue-600')
      expect(inProgressTab.className).toContain('text-white')
      expect(inProgressTab).toHaveAttribute('aria-pressed', 'true')
    })
  })

  it('build button for in-progress spec with all tasks closed shows updated tooltip without em-dash', async () => {
    const allClosedDocs = {
      docs: mockDocsResponse.docs.map((d) =>
        d.path === 'docs/spec/dashboard-redesign.md'
          ? { ...d, task_summary: { total: 4, open: 0, closed: 4 } }
          : d
      ),
    }
    mockedApiGet.mockResolvedValue(allClosedDocs)

    renderSpecs()

    await waitFor(() => {
      expect(screen.getByText('dashboard redesign')).toBeInTheDocument()
    })

    const cards = screen.getAllByTestId('spec-card')
    const designCard = cards.find((c) => c.textContent?.includes('dashboard redesign'))!
    fireEvent.click(designCard)

    await waitFor(() => {
      expect(screen.getByTestId('build-button')).toBeInTheDocument()
    })

    expect(screen.getByTestId('build-button')).toHaveAttribute(
      'title',
      'Every task is already closed. The spec is done.'
    )
  })
})

describe('claims: Building badge + inline note', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockedApiPost.mockResolvedValue({ result: 'ok', task_ids: [] })
  })

  it('shows inline note with "in terminal" next to the badge for terminal-source claims', async () => {
    const startedAt = new Date(Date.now() - 5 * 60 * 1000).toISOString()

    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') return Promise.resolve(mockDocsResponse)
      if (path === '/specs/templates') return Promise.resolve({ templates: [] })
      if (path.includes('auth-system') && path.includes('/tasks')) {
        return Promise.resolve({
          tasks: [],
          claims: [{ agent: 'yourOS', source: 'wrapper', started_at: startedAt, task_ids: [] }],
        })
      }
      if (path.includes('/tasks')) return Promise.resolve({ tasks: [], claims: [] })
      return Promise.resolve({})
    })

    renderSpecs()

    await waitFor(() => {
      expect(screen.getByText('auth system')).toBeInTheDocument()
    })

    const cards = screen.getAllByTestId('spec-card')
    const authCard = cards.find(c => c.textContent?.includes('auth system'))!
    fireEvent.click(authCard)

    await waitFor(() => {
      expect(screen.getByTestId('claim-source-chip')).toBeInTheDocument()
    })

    expect(screen.getByTestId('claim-source-chip').textContent).toContain('in wrapper')
    expect(screen.getByTestId('claim-source-chip').textContent).toContain('yourOS')
  })

  it('does not show claims-note when claims is empty', async () => {
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') return Promise.resolve(mockDocsResponse)
      if (path === '/specs/templates') return Promise.resolve({ templates: [] })
      if (path.includes('/tasks')) return Promise.resolve({ tasks: [], claims: [] })
      return Promise.resolve({})
    })

    renderSpecs()

    await waitFor(() => {
      expect(screen.getByText('auth system')).toBeInTheDocument()
    })

    const cards = screen.getAllByTestId('spec-card')
    const authCard = cards.find(c => c.textContent?.includes('auth system'))!
    fireEvent.click(authCard)

    await waitFor(() => {
      expect(screen.getByTestId('spec-detail')).toBeInTheDocument()
    })

    expect(screen.queryByTestId('claim-source-chip')).not.toBeInTheDocument()
  })
})

// --- FR-008 through FR-011: stage filter pills, chips, archive, husk ---

const mockStageDocsResponse = {
  docs: [
    {
      path: 'docs/draft/empty-idea.md',
      filename: 'empty-idea.md',
      title: 'empty idea',
      status: 'draft',
      stage: 'draft',
      created_at: '2026-01-01T00:00:00Z',
      promoted_at: '',
      body: 'rough idea',
    },
    {
      path: 'docs/spec/payment-flow.md',
      filename: 'payment-flow.md',
      title: 'payment flow',
      status: 'ready',
      stage: 'ready',
      created_at: '2026-02-01T00:00:00Z',
      promoted_at: '2026-02-05T00:00:00Z',
      body: 'Payment spec.',
      acceptance_criteria: [{ text: 'checkout works', checked: false }],
    },
    {
      path: 'docs/spec/dark-mode.md',
      filename: 'dark-mode.md',
      title: 'dark mode',
      status: 'in-progress',
      stage: 'in_progress',
      created_at: '2026-03-01T00:00:00Z',
      promoted_at: '2026-03-05T00:00:00Z',
      body: 'Dark mode spec.',
      task_summary: { total: 3, open: 1, closed: 2 },
    },
  ],
}

const mockHusk1 = {
  path: 'docs/draft/stale-a.md',
  filename: 'stale-a.md',
  title: 'stale draft a',
  status: 'draft',
  stage: 'draft',
  husk: true,
  husk_reason: 'no acceptance criteria found',
  created_at: '2025-12-01T00:00:00Z',
  promoted_at: '',
  body: '',
}

const mockHusk2 = {
  path: 'docs/draft/stale-b.md',
  filename: 'stale-b.md',
  title: 'stale draft b',
  status: 'draft',
  stage: 'draft',
  husk: true,
  husk_reason: 'placeholder-only acceptance criteria',
  created_at: '2025-12-02T00:00:00Z',
  promoted_at: '',
  body: '',
}

function renderSpecsWithStageData(extraDocs: object[] = []) {
  mockedApiGet.mockImplementation((path: string) => {
    if (path === '/specs') return Promise.resolve({
      docs: [...mockStageDocsResponse.docs, ...extraDocs],
    })
    if (path === '/specs/templates') return Promise.resolve({ templates: [] })
    if (path.includes('/tasks')) return Promise.resolve({ tasks: [], claims: [] })
    return Promise.resolve({})
  })
  return render(<MemoryRouter><Specs /></MemoryRouter>)
}

describe('FR-008: stage filter pills', () => {
  beforeEach(() => { vi.clearAllMocks() })

  it('renders stage filter pills for all four stages on the Specs tab', async () => {
    renderSpecsWithStageData()
    await waitFor(() => expect(screen.getByText('payment flow')).toBeInTheDocument())
    switchToSpecsTab()
    expect(screen.getByTestId('stage-filter-all')).toBeInTheDocument()
    expect(screen.getByTestId('stage-filter-draft')).toBeInTheDocument()
    expect(screen.getByTestId('stage-filter-ready')).toBeInTheDocument()
    expect(screen.getByTestId('stage-filter-in_progress')).toBeInTheDocument()
  })

  it('default filter shows all specs', async () => {
    renderSpecsWithStageData()
    await waitFor(() => expect(screen.getByText('payment flow')).toBeInTheDocument())
    expect(screen.getByText('payment flow')).toBeInTheDocument()
    expect(screen.getByText('dark mode')).toBeInTheDocument()
    expect(screen.getByText('empty idea')).toBeInTheDocument()
  })

  it('clicking All shows every spec', async () => {
    renderSpecsWithStageData()
    await waitFor(() => expect(screen.getByText('payment flow')).toBeInTheDocument())
    switchToSpecsTab()
    fireEvent.click(screen.getByTestId('stage-filter-all'))
    await waitFor(() => {
      expect(screen.getByText('empty idea')).toBeInTheDocument()
      expect(screen.getByText('dark mode')).toBeInTheDocument()
    })
  })

  it('clicking Draft shows only draft-stage specs', async () => {
    renderSpecsWithStageData()
    await waitFor(() => expect(screen.getByText('payment flow')).toBeInTheDocument())
    switchToSpecsTab()
    fireEvent.click(screen.getByTestId('stage-filter-draft'))
    await waitFor(() => expect(screen.getByText('empty idea')).toBeInTheDocument())
    expect(screen.queryByText('payment flow')).not.toBeInTheDocument()
    expect(screen.queryByText('old feature')).not.toBeInTheDocument()
  })

  it('each spec card renders a stage chip with the doc stage', async () => {
    renderSpecsWithStageData()
    switchToSpecsTab()
    fireEvent.click(screen.getByTestId('stage-filter-all'))
    await waitFor(() => expect(screen.getAllByTestId('stage-chip').length).toBeGreaterThan(0))
    const chips = screen.getAllByTestId('stage-chip').map(c => c.textContent)
    expect(chips).toContain('Ready')
    expect(chips).toContain('In Progress')
  })
})



describe('FR-010: empty draft tag', () => {
  beforeEach(() => { vi.clearAllMocks() })

  it('shows Empty draft tag on an empty spec', async () => {
    renderSpecsWithStageData([mockHusk1])
    switchToSpecsTab()
    fireEvent.click(screen.getByTestId('stage-filter-all'))
    await waitFor(() => expect(screen.getByText('stale draft a')).toBeInTheDocument())
    expect(screen.getByTestId('husk-tag')).toBeInTheDocument()
  })

  it('Empty draft tag title shows husk_reason', async () => {
    renderSpecsWithStageData([mockHusk1])
    switchToSpecsTab()
    fireEvent.click(screen.getByTestId('stage-filter-all'))
    await waitFor(() => expect(screen.getByTestId('husk-tag')).toBeInTheDocument())
    expect(screen.getByTestId('husk-tag').getAttribute('title')).toBe('no acceptance criteria found')
  })
})

describe('FR-011: bulk delete empty drafts', () => {
  beforeEach(() => { vi.clearAllMocks() })

  it('shows delete empty drafts button when 2 or more empty drafts are visible', async () => {
    renderSpecsWithStageData([mockHusk1, mockHusk2])
    switchToSpecsTab()
    fireEvent.click(screen.getByTestId('stage-filter-all'))
    await waitFor(() => expect(screen.getByTestId('delete-all-husks-button')).toBeInTheDocument())
  })

  it('does NOT show delete empty drafts button when fewer than 2 empty drafts are visible', async () => {
    renderSpecsWithStageData([mockHusk1])
    switchToSpecsTab()
    fireEvent.click(screen.getByTestId('stage-filter-all'))
    await waitFor(() => expect(screen.getByText('stale draft a')).toBeInTheDocument())
    expect(screen.queryByTestId('delete-all-husks-button')).not.toBeInTheDocument()
  })

  it('delete empty drafts button calls DELETE for each old empty draft', async () => {
    const mockedApiDelete = vi.mocked(api.delete)
    mockedApiDelete.mockResolvedValue(undefined)
    renderSpecsWithStageData([mockHusk1, mockHusk2])
    switchToSpecsTab()
    fireEvent.click(screen.getByTestId('stage-filter-all'))
    await waitFor(() => expect(screen.getByTestId('delete-all-husks-button')).toBeInTheDocument())
    fireEvent.click(screen.getByTestId('delete-all-husks-button'))
    await waitFor(() => {
      expect(mockedApiDelete).toHaveBeenCalledWith(expect.stringMatching(/stale-a/))
      expect(mockedApiDelete).toHaveBeenCalledWith(expect.stringMatching(/stale-b/))
    })
  })
})

describe('SpecBody', () => {
  it('renders ### headings as h4 elements, not literal ### text', () => {
    render(<SpecBody body={'### Block 1: Foo\nsome paragraph'} />)
    expect(screen.getByRole('heading', { level: 4, name: 'Block 1: Foo' })).toBeInTheDocument()
    expect(screen.queryByText('### Block 1: Foo')).toBeNull()
  })

  it('renders ## headings as h3 elements', () => {
    render(<SpecBody body={'## Overview\nsome text'} />)
    expect(screen.getByRole('heading', { level: 3, name: 'Overview' })).toBeInTheDocument()
  })

  it('renders # headings as h2 elements', () => {
    render(<SpecBody body={'# Title\nsome text'} />)
    expect(screen.getByRole('heading', { level: 2, name: 'Title' })).toBeInTheDocument()
  })

  it('renders fenced code block inside a <pre> element with monospace and whitespace-pre classes', () => {
    const body = '## Flow\n```\n┌─────────┐\n│  start  │\n└─────────┘\n```\nafter'
    const { container } = render(<SpecBody body={body} />)
    const pre = container.querySelector('pre')
    expect(pre).not.toBeNull()
    expect(pre!.className).toContain('font-mono')
    expect(pre!.className).toContain('whitespace-pre')
    expect(pre!.className).toContain('overflow-x-auto')
  })

  it('preserves ASCII art alignment inside fenced code block', () => {
    const asciiArt = '┌─────────┐\n│  start  │\n│         │\n└─────────┘'
    const body = '```\n' + asciiArt + '\n```'
    const { container } = render(<SpecBody body={body} />)
    const code = container.querySelector('pre code')
    expect(code).not.toBeNull()
    expect(code!.textContent).toBe(asciiArt)
  })

  it('does not render the ``` fence markers as visible text', () => {
    const body = '```\nsome code\n```'
    render(<SpecBody body={body} />)
    expect(screen.queryByText('```')).toBeNull()
  })

  it('renders content after a code block normally', () => {
    const body = '```\ncode here\n```\nNormal paragraph'
    render(<SpecBody body={body} />)
    expect(screen.getByText('Normal paragraph')).toBeInTheDocument()
  })

  it('handles fenced code block with language tag (```text)', () => {
    const body = '```text\nline one\nline two\n```'
    const { container } = render(<SpecBody body={body} />)
    const code = container.querySelector('pre code')
    expect(code).not.toBeNull()
    expect(code!.textContent).toBe('line one\nline two')
  })

  it('flushes an unclosed code block at end of document', () => {
    const body = '```\nunclosed block\nmore lines'
    const { container } = render(<SpecBody body={body} />)
    const pre = container.querySelector('pre')
    expect(pre).not.toBeNull()
    expect(pre!.textContent).toContain('unclosed block')
  })

  it('renders GFM pipe tables as HTML table elements →1711', () => {
    const body = '| Layer | State today | Action |\n|---|---|---|\n| Auth | broken | fix it |'
    const { container } = render(<SpecBody body={body} />)
    expect(container.querySelector('table')).not.toBeNull()
    expect(container.querySelector('th')).not.toBeNull()
    expect(container.querySelector('td')).not.toBeNull()
    expect(screen.getByText('Layer')).toBeInTheDocument()
    expect(screen.getByText('broken')).toBeInTheDocument()
  })

  it('does not render pipe table separators as visible text →1711', () => {
    const body = '| A | B |\n|---|---|\n| x | y |'
    render(<SpecBody body={body} />)
    expect(screen.queryByText(/---/)).toBeNull()
  })

  it('wraps long unbroken tokens so they cannot overflow the card →2554', () => {
    // 120-char unbroken token, like a pytest identifier or a file path.
    const longToken =
      'test_pattern_watcher_v2.py::test_read_context_for_turn_calls_recall_fault_with_correct_args_' +
      'x'.repeat(28)
    expect(longToken.length).toBe(120)
    const { container } = render(
      <SpecBody body={`Paragraph with ${longToken}\n- list item ${longToken}`} />
    )
    // The wrapping class lives on the SpecBody root container so it covers
    // every paragraph, list item, and inline code child at once.
    const root = container.firstElementChild as HTMLElement
    expect(root).not.toBeNull()
    expect(root.className).toContain('break-words')
  })
})

describe('Specs focus from kanban link (→1501)', () => {
  it('scrolls matching spec into view when ?focus=<path>', async () => {
    const scrollIntoViewMock = vi.fn()
    Element.prototype.scrollIntoView = scrollIntoViewMock

    mockedApiGet.mockImplementation((url: string) => {
      if (url === '/specs') return Promise.resolve({ docs: [mockDocsResponse.docs[0]] })
      if (url.startsWith('/specs/') && url.endsWith('/tasks')) return Promise.resolve({ tasks: [] })
      return Promise.resolve({})
    })

    render(
      <MemoryRouter initialEntries={['/specs?focus=docs%2Fdraft%2Fonboarding-flow.md']}>
        <Specs />
      </MemoryRouter>
    )

    await waitFor(() => {
      expect(screen.getByText('onboarding flow')).toBeInTheDocument()
    })

    await waitFor(() => {
      expect(scrollIntoViewMock).toHaveBeenCalled()
    })
  })

  it('does NOT re-scroll when docs refresh after initial scroll (→1664)', async () => {
    const scrollIntoViewMock = vi.fn()
    Element.prototype.scrollIntoView = scrollIntoViewMock
    const { bumpSpecs, _resetSidebarBus } = await import('../lib/sidebarBus')
    _resetSidebarBus()

    mockedApiGet.mockImplementation((url: string) => {
      if (url === '/specs') return Promise.resolve({ docs: [mockDocsResponse.docs[0]] })
      if (url.startsWith('/specs/') && url.endsWith('/tasks')) return Promise.resolve({ tasks: [] })
      return Promise.resolve({})
    })

    render(
      <MemoryRouter initialEntries={['/specs?focus=docs%2Fdraft%2Fonboarding-flow.md']}>
        <Specs />
      </MemoryRouter>
    )

    await waitFor(() => {
      expect(screen.getByText('onboarding flow')).toBeInTheDocument()
    })

    await waitFor(() => {
      expect(scrollIntoViewMock).toHaveBeenCalledTimes(1)
    })

    // Simulate a real-time spec update (what onSpecsChange triggers in production)
    bumpSpecs()

    // Give React time to re-render and the effect to potentially re-fire
    await new Promise((r) => setTimeout(r, 200))

    // Scroll must NOT have fired again
    expect(scrollIntoViewMock).toHaveBeenCalledTimes(1)
  })
})

describe('inline spec body editing', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') return Promise.resolve({ docs: [mockDocsResponse.docs[0]] })
      if (path === '/specs/templates') return Promise.resolve({ templates: [] })
      if (path.includes('/tasks')) return Promise.resolve({ tasks: [] })
      if (path.includes('spawn-preflight')) return Promise.resolve({ conflicts: [] })
      return Promise.resolve({})
    })
    mockedApiPost.mockResolvedValue({ result: 'ok', task_ids: [] })
  })

  it('Edit button appears in expanded detail and opens textarea with existing body', async () => {
    renderSpecs()
    await waitFor(() => expect(screen.getByText('onboarding flow')).toBeInTheDocument())
    const cards = screen.getAllByTestId('spec-card')
    const card = cards.find(c => c.textContent?.includes('onboarding flow'))!
    fireEvent.click(card)
    await waitFor(() => expect(screen.getByTestId('spec-detail')).toBeInTheDocument())
    const editBtn = screen.getByTestId('edit-spec-body-button')
    expect(editBtn).toBeInTheDocument()
    expect(screen.queryByTestId('spec-body-textarea')).not.toBeInTheDocument()
    fireEvent.click(editBtn)
    const textarea = screen.getByTestId('spec-body-textarea')
    expect(textarea).toBeInTheDocument()
    expect((textarea as HTMLTextAreaElement).value).toContain('Plan the onboarding experience')
  })

  it('Save calls api.patch with new body and returns to read mode', async () => {
    const mockedApiPatch = vi.mocked(api.patch)
    mockedApiPatch.mockResolvedValue({ ok: true })
    renderSpecs()
    await waitFor(() => expect(screen.getByText('onboarding flow')).toBeInTheDocument())
    const cards = screen.getAllByTestId('spec-card')
    const card = cards.find(c => c.textContent?.includes('onboarding flow'))!
    fireEvent.click(card)
    await waitFor(() => expect(screen.getByTestId('spec-detail')).toBeInTheDocument())
    fireEvent.click(screen.getByTestId('edit-spec-body-button'))
    const textarea = screen.getByTestId('spec-body-textarea')
    fireEvent.change(textarea, { target: { value: 'Updated body text' } })
    fireEvent.click(screen.getByTestId('save-spec-body-button'))
    await waitFor(() => {
      expect(mockedApiPatch).toHaveBeenCalledWith(
        '/specs/docs/draft/onboarding-flow.md/body',
        { body: 'Updated body text' }
      )
    })
    await waitFor(() => {
      expect(screen.queryByTestId('spec-body-textarea')).not.toBeInTheDocument()
      expect(screen.getByTestId('edit-spec-body-button')).toBeInTheDocument()
    })
  })

  it('keeps the typed text and explains when the spec changed during editing', async () => {
    const mockedApiPatch = vi.mocked(api.patch)
    mockedApiPatch.mockRejectedValue(Object.assign(new Error('conflict'), { status: 409 }))
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs')
        return Promise.resolve({ docs: [{ ...mockDocsResponse.docs[0], spec_revision: 6 }] })
      if (path === '/specs/templates') return Promise.resolve({ templates: [] })
      if (path.includes('/tasks')) return Promise.resolve({ tasks: [] })
      return Promise.resolve({})
    })
    renderSpecs()
    await waitFor(() => expect(screen.getByText('onboarding flow')).toBeInTheDocument())
    const card = screen
      .getAllByTestId('spec-card')
      .find((c) => c.textContent?.includes('onboarding flow'))!
    fireEvent.click(card)
    fireEvent.click(await screen.findByTestId('edit-spec-body-button'))
    fireEvent.change(screen.getByTestId('spec-body-textarea'), { target: { value: 'My edit' } })
    fireEvent.click(screen.getByTestId('save-spec-body-button'))

    expect(await screen.findByText(/this spec changed while you were editing/i)).toBeInTheDocument()
    expect(mockedApiPatch).toHaveBeenCalledWith('/specs/docs/draft/onboarding-flow.md/body', {
      body: 'My edit',
      expected_revision: 6,
    })
    expect((screen.getByTestId('spec-body-textarea') as HTMLTextAreaElement).value).toBe('My edit')
  })

  it('Cancel returns to read mode without saving', async () => {
    const mockedApiPatch = vi.mocked(api.patch)
    renderSpecs()
    await waitFor(() => expect(screen.getByText('onboarding flow')).toBeInTheDocument())
    const cards = screen.getAllByTestId('spec-card')
    const card = cards.find(c => c.textContent?.includes('onboarding flow'))!
    fireEvent.click(card)
    await waitFor(() => expect(screen.getByTestId('spec-detail')).toBeInTheDocument())
    fireEvent.click(screen.getByTestId('edit-spec-body-button'))
    fireEvent.change(screen.getByTestId('spec-body-textarea'), { target: { value: 'discarded' } })
    fireEvent.click(screen.getByTestId('cancel-spec-body-button'))
    expect(screen.queryByTestId('spec-body-textarea')).not.toBeInTheDocument()
    expect(mockedApiPatch).not.toHaveBeenCalled()
  })
})

describe('ClaimSourceChip attribution chips on spec rows', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockedApiPost.mockResolvedValue({ result: 'ok', task_ids: [] })
  })

  it('renders no chip when claims array is empty', async () => {
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') return Promise.resolve(mockDocsResponse)
      if (path === '/specs/templates') return Promise.resolve({ templates: [] })
      if (path.includes('/tasks')) return Promise.resolve({ tasks: [], claims: [] })
      return Promise.resolve({})
    })

    renderSpecs()

    await waitFor(() => {
      expect(screen.getByText('auth system')).toBeInTheDocument()
    })

    const cards = screen.getAllByTestId('spec-card')
    const authCard = cards.find(c => c.textContent?.includes('auth system'))!
    fireEvent.click(authCard)

    await waitFor(() => {
      expect(screen.getByTestId('spec-detail')).toBeInTheDocument()
    })

    expect(screen.queryByTestId('claim-source-chip')).not.toBeInTheDocument()
  })

  it('renders one chip with agent name and source for a single claim', async () => {
    const startedAt = new Date(Date.now() - 3 * 60 * 1000).toISOString()

    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') return Promise.resolve(mockDocsResponse)
      if (path === '/specs/templates') return Promise.resolve({ templates: [] })
      if (path.includes('auth-system') && path.includes('/tasks')) {
        return Promise.resolve({
          tasks: [],
          claims: [{ agent: 'gemini-cli', source: 'agent', started_at: startedAt, task_ids: [] }],
        })
      }
      if (path.includes('/tasks')) return Promise.resolve({ tasks: [], claims: [] })
      return Promise.resolve({})
    })

    renderSpecs()

    await waitFor(() => {
      expect(screen.getByText('auth system')).toBeInTheDocument()
    })

    const cards = screen.getAllByTestId('spec-card')
    const authCard = cards.find(c => c.textContent?.includes('auth system'))!
    fireEvent.click(authCard)

    await waitFor(() => {
      expect(screen.getByTestId('claim-source-chip')).toBeInTheDocument()
    })

    const chip = screen.getByTestId('claim-source-chip')
    expect(chip.textContent).toContain('gemini-cli')
    expect(chip.textContent).toContain('in agent')
  })

  it('renders two chips when two claims are present', async () => {
    const startedAt = new Date(Date.now() - 2 * 60 * 1000).toISOString()

    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') return Promise.resolve(mockDocsResponse)
      if (path === '/specs/templates') return Promise.resolve({ templates: [] })
      if (path.includes('auth-system') && path.includes('/tasks')) {
        return Promise.resolve({
          tasks: [],
          claims: [
            { agent: 'gemini-cli', source: 'agent', started_at: startedAt, task_ids: [] },
            { agent: 'claude-terminal', source: 'slash', started_at: startedAt, task_ids: [] },
          ],
        })
      }
      if (path.includes('/tasks')) return Promise.resolve({ tasks: [], claims: [] })
      return Promise.resolve({})
    })

    renderSpecs()

    await waitFor(() => {
      expect(screen.getByText('auth system')).toBeInTheDocument()
    })

    const cards = screen.getAllByTestId('spec-card')
    const authCard = cards.find(c => c.textContent?.includes('auth system'))!
    fireEvent.click(authCard)

    await waitFor(() => {
      expect(screen.getAllByTestId('claim-source-chip')).toHaveLength(2)
    })

    const chips = screen.getAllByTestId('claim-source-chip')
    expect(chips[0].textContent).toContain('gemini-cli')
    expect(chips[1].textContent).toContain('claude-termin')
  })

  it('renders chip for source=passive (git-commit watcher detection)', async () => {
    const startedAt = new Date(Date.now() - 7 * 60 * 1000).toISOString()

    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') return Promise.resolve(mockDocsResponse)
      if (path === '/specs/templates') return Promise.resolve({ templates: [] })
      if (path.includes('auth-system') && path.includes('/tasks')) {
        return Promise.resolve({
          tasks: [],
          claims: [{ agent: 'tori', source: 'passive', started_at: startedAt, task_ids: [] }],
        })
      }
      if (path.includes('/tasks')) return Promise.resolve({ tasks: [], claims: [] })
      return Promise.resolve({})
    })

    renderSpecs()

    await waitFor(() => {
      expect(screen.getByText('auth system')).toBeInTheDocument()
    })

    const cards = screen.getAllByTestId('spec-card')
    const authCard = cards.find(c => c.textContent?.includes('auth system'))!
    fireEvent.click(authCard)

    await waitFor(() => {
      expect(screen.getByTestId('claim-source-chip')).toBeInTheDocument()
    })

    const chip = screen.getByTestId('claim-source-chip')
    expect(chip.textContent).toContain('tori')
    expect(chip.textContent).toContain('in passive')
  })
})

describe('stage chip tooltip for active claims (FR-014)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockedApiPost.mockResolvedValue({ result: 'ok', task_ids: [] })
  })

  it('stage chip has a title attribute containing claim count and agent name when claims are present', async () => {
    const startedAt = new Date(Date.now() - 5 * 60 * 1000).toISOString()

    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') return Promise.resolve(mockDocsResponse)
      if (path === '/specs/templates') return Promise.resolve({ templates: [] })
      if (path.includes('auth-system') && path.includes('/tasks')) {
        return Promise.resolve({
          tasks: [],
          claims: [{ agent: 'jen-1234', source: 'slash', started_at: startedAt, task_ids: [] }],
        })
      }
      if (path.includes('/tasks')) return Promise.resolve({ tasks: [], claims: [] })
      return Promise.resolve({})
    })

    renderSpecs()

    await waitFor(() => {
      expect(screen.getByText('auth system')).toBeInTheDocument()
    })

    const cards = screen.getAllByTestId('spec-card')
    const authCard = cards.find(c => c.textContent?.includes('auth system'))!
    fireEvent.click(authCard)

    await waitFor(() => {
      expect(screen.getByTestId('claim-source-chip')).toBeInTheDocument()
    })

    const stageChip = authCard.querySelector('[data-testid="stage-chip"]') as HTMLElement
    expect(stageChip).not.toBeNull()
    expect(stageChip.title).toContain('1 active claim')
    expect(stageChip.title).toContain('jen-1234')
    expect(stageChip.title).toContain('in slash')
  })

  it('stage chip has no title when there are no active claims', async () => {
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') return Promise.resolve(mockDocsResponse)
      if (path === '/specs/templates') return Promise.resolve({ templates: [] })
      if (path.includes('/tasks')) return Promise.resolve({ tasks: [], claims: [] })
      return Promise.resolve({})
    })

    renderSpecs()

    await waitFor(() => {
      expect(screen.getByText('auth system')).toBeInTheDocument()
    })

    const cards = screen.getAllByTestId('spec-card')
    const authCard = cards.find(c => c.textContent?.includes('auth system'))!
    fireEvent.click(authCard)

    await waitFor(() => {
      expect(screen.getByTestId('spec-detail')).toBeInTheDocument()
    })

    const stageChip = authCard.querySelector('[data-testid="stage-chip"]') as HTMLElement
    expect(stageChip).not.toBeNull()
    expect(stageChip.title).toBeFalsy()
  })
})

// E2E journey tests for →1925, →1926, →1927
// These walk the full specs journey as a user would: list → pick → build → result.
describe('E2E journey: specs list → pick → build (→1925 →1926 →1927)', () => {
  const journeySpec = {
    path: 'docs/spec/e2e-journey.md',
    filename: 'e2e-journey.md',
    title: 'e2e journey spec',
    status: 'spec' as const,
    created_at: '2026-05-29T00:00:00Z',
    promoted_at: '2026-05-29T00:00:00Z',
    body: '## Goal\nVerify the full journey.\n\n- [ ] spec works end to end\n- [ ] build button is present',
    acceptance_criteria: [
      { text: 'spec works end to end', checked: false },
      { text: 'build button is present', checked: false },
    ],
  }

  const allDoneSpec = {
    path: 'docs/spec/all-criteria-done.md',
    filename: 'all-criteria-done.md',
    title: 'all criteria done spec',
    status: 'spec' as const,
    created_at: '2026-05-29T00:00:00Z',
    promoted_at: '2026-05-29T00:00:00Z',
    body: '- [x] first criterion done\n- [x] second criterion done',
    acceptance_criteria: [
      { text: 'first criterion done', checked: true },
      { text: 'second criterion done', checked: true },
    ],
  }

  function mockApiForJourney() {
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') return Promise.resolve({ docs: [journeySpec, allDoneSpec] })
      if (path === '/specs/templates') return Promise.resolve({ templates: [] })
      if (path.includes('spawn-preflight')) return Promise.resolve({ conflicts: [] })
      if (path.includes('/tasks')) return Promise.resolve({ tasks: [], claims: [] })
      return Promise.resolve({})
    })
  }

  beforeEach(() => {
    vi.clearAllMocks()
    mockApiForJourney()
    mockedApiPost.mockResolvedValue({ agents: ['builder-xyz'], message: 'Build started' })
  })

  // →1925: Opening a spec from the list shows its title and AC in the same
  // view with no blank or error state.
  it('→1925: specs list renders without blank state; clicking a spec shows title and acceptance criteria', async () => {
    renderSpecs()

    // List renders: at least one spec is visible, no empty-state placeholder
    await waitFor(() => expect(screen.getByText('e2e journey spec')).toBeInTheDocument())
    expect(screen.queryByText('No specs yet')).not.toBeInTheDocument()

    // Click the spec card
    const cards = screen.getAllByTestId('spec-card')
    const card = cards.find(c => c.textContent?.includes('e2e journey spec'))!
    expect(card).toBeDefined()
    fireEvent.click(card)

    // spec-detail opens immediately in the same view, no navigation, no blank
    await waitFor(() => expect(screen.getByTestId('spec-detail')).toBeInTheDocument())

    // Title is still visible
    expect(screen.getByText('e2e journey spec')).toBeInTheDocument()

    // Acceptance criteria section is present with the correct items
    expect(screen.getByTestId('acceptance-criteria')).toBeInTheDocument()
    expect(screen.getByText('spec works end to end')).toBeInTheDocument()
    expect(screen.getByText('build button is present')).toBeInTheDocument()
  })

  // →1926: The build button is present and enabled; pressing it starts a build
  // whose outcome appears in the result panel (the in-page "activity" feed).
  it('→1926: build button is present and enabled; clicking it shows a build result with agent names', async () => {
    // After a successful build the backend flips the spec to "in-progress".
    // The component re-fetches /specs and auto-switches to the In Progress tab.
    // Mirror that here so the spec stays visible after the tab switch.
    let specsCallCount = 0
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') {
        specsCallCount += 1
        const base = { docs: [journeySpec, allDoneSpec] }
        if (specsCallCount === 1) return Promise.resolve(base)
        return Promise.resolve({
          docs: base.docs.map(d =>
            d.path === journeySpec.path ? { ...d, status: 'in-progress' } : d
          ),
        })
      }
      if (path === '/specs/templates') return Promise.resolve({ templates: [] })
      if (path.includes('spawn-preflight')) return Promise.resolve({ conflicts: [] })
      if (path.includes('/tasks')) return Promise.resolve({ tasks: [], claims: [] })
      return Promise.resolve({})
    })

    renderSpecs()

    await waitFor(() => expect(screen.getByText('e2e journey spec')).toBeInTheDocument())

    const cards = screen.getAllByTestId('spec-card')
    const card = cards.find(c => c.textContent?.includes('e2e journey spec'))!
    fireEvent.click(card)

    // Build button is present and not disabled
    await waitFor(() => expect(screen.getByTestId('build-button')).toBeInTheDocument())
    const btn = screen.getByTestId('build-button')
    expect(btn).not.toBeDisabled()

    // Click Build it
    fireEvent.click(btn)

    // Build result panel appears with the spawned agent name
    await waitFor(() => expect(screen.getByTestId('build-result')).toBeInTheDocument())
    const agentChip = screen.getByTestId('build-agent-name')
    expect(agentChip.textContent).toBe('builder-xyz')

    // "Watch in the Agents tab" link is present
    expect(screen.getByTestId('build-agents-link')).toBeInTheDocument()
  })

  // →1927: A spec with all criteria checked shows a single "Ready" indicator
  // and no duplicate or stale status pill.
  it('→1927: spec with all criteria checked shows exactly one Ready stage chip and no status-badge duplicates', async () => {
    renderSpecs()

    await waitFor(() => expect(screen.getByText('all criteria done spec')).toBeInTheDocument())

    const cards = screen.getAllByTestId('spec-card')
    const card = cards.find(c => c.textContent?.includes('all criteria done spec'))!
    expect(card).toBeDefined()

    // Exactly one stage-chip on the card, saying "Ready"
    const chips = card.querySelectorAll('[data-testid="stage-chip"]')
    expect(chips).toHaveLength(1)
    expect(chips[0].textContent).toBe('Ready')

    // No separate status-badge (no duplicate pill)
    expect(card.querySelectorAll('[data-testid="status-badge"]')).toHaveLength(0)

    // Expand: detail opens, still only one stage-chip, still no status-badge
    fireEvent.click(card)
    await waitFor(() => expect(screen.getByTestId('spec-detail')).toBeInTheDocument())

    const chipsAfterExpand = card.querySelectorAll('[data-testid="stage-chip"]')
    expect(chipsAfterExpand).toHaveLength(1)
    expect(chipsAfterExpand[0].textContent).toBe('Ready')
    expect(screen.queryAllByTestId('status-badge')).toHaveLength(0)
  })

  // A#7: task-count-pill is removed; TaskProgressBar shows counts instead
  it('A#7: task-count-pill is never rendered even when spec has tasks', async () => {
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') return Promise.resolve(mockDocsResponse)
      if (path === '/specs/templates') return Promise.resolve({ templates: [] })
      if (path.includes('/tasks')) return Promise.resolve({ tasks: [] })
      return Promise.resolve({})
    })
    renderSpecs()

    await waitFor(() => expect(mockedApiGet).toHaveBeenCalledWith('/specs'))
    switchToSpecsTab()
    fireEvent.click(screen.getByTestId('stage-filter-all'))

    // auth-system has task_summary: { total: 2, open: 2, closed: 0 }
    await waitFor(() => expect(screen.getByText('auth system')).toBeInTheDocument())

    const cards = screen.getAllByTestId('spec-card')
    const authCard = cards.find(c => c.textContent?.includes('auth system'))!
    expect(authCard).toBeDefined()

    // Pill must be absent; TaskProgressBar already shows the task count
    expect(authCard.querySelector('[data-testid="task-count-pill"]')).toBeNull()
  })

  // A#8: no "Plan waves" action appears in spec row actions
  it('A#8: spec row contains no "Plan waves" text', async () => {
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') return Promise.resolve(mockDocsResponse)
      if (path === '/specs/templates') return Promise.resolve({ templates: [] })
      if (path.includes('/tasks')) return Promise.resolve({ tasks: [] })
      return Promise.resolve({})
    })
    renderSpecs()
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalledWith('/specs'))
    switchToSpecsTab()
    fireEvent.click(screen.getByTestId('stage-filter-all'))
    await waitFor(() => expect(screen.getByText('auth system')).toBeInTheDocument())

    expect(screen.queryByText('Plan waves')).toBeNull()
  })

  // B5: "Review spec" button opens SpawnAgentModal
  it('B5: review-spec-button opens SpawnGeminiModal for that spec', async () => {
    // Override E2E mock: use the full mockDocsResponse which has auth-system
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') return Promise.resolve(mockDocsResponse)
      if (path === '/specs/templates') return Promise.resolve({ templates: [] })
      if (path.includes('/tasks')) return Promise.resolve({ tasks: [] })
      return Promise.resolve({})
    })
    renderSpecs()

    // Wait for API to load, then show all stages
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalledWith('/specs'))
    switchToSpecsTab()
    fireEvent.click(screen.getByTestId('stage-filter-all'))

    await waitFor(() => expect(screen.getByText('auth system')).toBeInTheDocument())

    const cards = screen.getAllByTestId('spec-card')
    const authCard = cards.find(c => c.textContent?.includes('auth system'))!
    expect(authCard).toBeDefined()

    openSpecOverflow(authCard)
    const reviewBtn = screen.getByTestId('review-spec-button') as HTMLButtonElement
    expect(reviewBtn).not.toBeNull()

    // Modal is not visible yet
    expect(screen.queryByTestId('spawn-agent-modal')).toBeNull()

    // Click review button. stopPropagation prevents the card from also expanding.
    fireEvent.click(reviewBtn)

    // Modal appears
    await waitFor(() => expect(screen.getByTestId('spawn-agent-modal')).toBeInTheDocument())

    // Title inside the modal matches the spec title
    expect(screen.getByTestId('spawn-agent-modal').textContent).toContain('auth system')
  })

  // --- E3: Drift panel actions (→2139) ---

  describe('E3 drift panel actions', () => {
    const DRIFT_REVIEW = {
      spec_path: 'docs/spec/auth-system.md',
      readiness: { ready: false, file_path: null, checks: [] },
      drift: {
        drift: true,
        acked: false,
        items: [{ kind: 'unchecked_after_done', detail: '2 items still unchecked.' }],
        summary: '1 drift item.',
      },
      constitution: { principles: [], violations: [] },
    }

    beforeEach(() => {
      mockedApiGet.mockImplementation((path: string) => {
        if (path === '/specs') return Promise.resolve(mockDocsResponse)
        if (path.includes('/review')) return Promise.resolve(DRIFT_REVIEW)
        if (path === '/specs/templates') return Promise.resolve({ templates: [] })
        if (path.includes('/tasks')) return Promise.resolve({ tasks: [] })
        if (path.includes('spawn-preflight')) return Promise.resolve({ conflicts: [] })
        return Promise.resolve({})
      })
    })

    it('shows drift action buttons when spec has unacknowledged drift', async () => {
      renderSpecs()
      await waitFor(() => expect(mockedApiGet).toHaveBeenCalledWith('/specs'))
      switchToSpecsTab()
      fireEvent.click(screen.getByTestId('stage-filter-all'))
      await waitFor(() => expect(screen.getByText('auth system')).toBeInTheDocument())

      const cards = screen.getAllByTestId('spec-card')
      const authCard = cards.find(c => c.textContent?.includes('auth system'))!
      fireEvent.click(authCard)

      await waitFor(() => expect(screen.getByTestId('spec-detail')).toBeInTheDocument())
      await waitFor(() => expect(screen.getByTestId('drift-actions')).toBeInTheDocument())

      expect(screen.getByTestId('drift-reconcile-btn')).toBeInTheDocument()
      expect(screen.getByTestId('drift-ack-btn')).toBeInTheDocument()
    })

    it('"Update spec to match code" posts to drift/reconcile endpoint', async () => {
      mockedApiPost.mockResolvedValue({
        drift: { drift: false, acked: false, items: [], summary: 'No drift.' },
        reconciled: true,
      })

      renderSpecs()
      await waitFor(() => expect(mockedApiGet).toHaveBeenCalledWith('/specs'))
      switchToSpecsTab()
      fireEvent.click(screen.getByTestId('stage-filter-all'))
      await waitFor(() => expect(screen.getByText('auth system')).toBeInTheDocument())

      const cards = screen.getAllByTestId('spec-card')
      const authCard = cards.find(c => c.textContent?.includes('auth system'))!
      fireEvent.click(authCard)

      await waitFor(() => expect(screen.getByTestId('drift-reconcile-btn')).toBeInTheDocument())
      fireEvent.click(screen.getByTestId('drift-reconcile-btn'))

      await waitFor(() =>
        expect(mockedApiPost).toHaveBeenCalledWith(
          '/specs/docs/spec/auth-system.md/drift/reconcile',
          {}
        )
      )
    })

    it('"Keep as is" posts to drift/ack endpoint', async () => {
      mockedApiPost.mockResolvedValue({
        acked: true,
        drift: { drift: true, acked: true, items: [], summary: '1 drift item.' },
      })

      renderSpecs()
      await waitFor(() => expect(mockedApiGet).toHaveBeenCalledWith('/specs'))
      switchToSpecsTab()
      fireEvent.click(screen.getByTestId('stage-filter-all'))
      await waitFor(() => expect(screen.getByText('auth system')).toBeInTheDocument())

      const cards = screen.getAllByTestId('spec-card')
      const authCard = cards.find(c => c.textContent?.includes('auth system'))!
      fireEvent.click(authCard)

      await waitFor(() => expect(screen.getByTestId('drift-ack-btn')).toBeInTheDocument())
      fireEvent.click(screen.getByTestId('drift-ack-btn'))

      await waitFor(() =>
        expect(mockedApiPost).toHaveBeenCalledWith(
          '/specs/docs/spec/auth-system.md/drift/ack',
          {}
        )
      )

      // After ack response returns acked=true, drift actions should disappear
      await waitFor(() =>
        expect(screen.queryByTestId('drift-actions')).not.toBeInTheDocument()
      )
    })
  })
})

// ─── E4: SpecReview fresh-eyes verify button ──────────────────────────────────

import { SpecReview } from '../components/SpecReview'

describe('SpecReview fresh verify (E4)', () => {
  const mockReviewData = {
    spec_path: 'docs/spec/plan.md',
    readiness: {
      ready: true,
      file_path: null,
      checks: [{ name: 'check', passed: true, detail: '', required: true }],
    },
    drift: { drift: false, acked: false, items: [], summary: 'No drift.' },
    constitution: { principles: [], violations: [] },
  }

  beforeEach(() => {
    vi.clearAllMocks()
    mockedApiGet.mockResolvedValue(mockReviewData)
    mockedApiPost.mockResolvedValue({ fresh: true, ok: true, summary: 'All requirements tested.' })
  })

  it('renders the Fresh eyes button', async () => {
    render(
      <MemoryRouter>
        <SpecReview specPath="docs/spec/plan.md" />
      </MemoryRouter>
    )
    await waitFor(() => expect(screen.getByTestId('fresh-verify-btn')).toBeTruthy())
  })

  it('calls /verify?fresh=true when Fresh eyes clicked', async () => {
    render(
      <MemoryRouter>
        <SpecReview specPath="docs/spec/plan.md" />
      </MemoryRouter>
    )
    await waitFor(() => expect(screen.getByTestId('fresh-verify-btn')).toBeTruthy())
    fireEvent.click(screen.getByTestId('fresh-verify-btn'))
    await waitFor(() => expect(mockedApiPost).toHaveBeenCalledWith(
      '/specs/docs/spec/plan.md/verify?fresh=true',
      {}
    ))
  })

  it('shows the fresh verify result after click', async () => {
    render(
      <MemoryRouter>
        <SpecReview specPath="docs/spec/plan.md" />
      </MemoryRouter>
    )
    await waitFor(() => expect(screen.getByTestId('fresh-verify-btn')).toBeTruthy())
    fireEvent.click(screen.getByTestId('fresh-verify-btn'))
    await waitFor(() => expect(screen.getByTestId('fresh-verify-result')).toBeTruthy())
    expect(screen.getByTestId('fresh-verify-result').textContent).toContain('All requirements tested.')
  })
})


// →2231-→2234: done with unchecked criteria. The board never blocks marking
// done; it shows the spec as fully done only when every criterion is checked,
// and the review step lets the person tick the criteria they confirm.
describe('Done with unchecked criteria (→2231-→2234)', () => {
  const mockedApiPatch = vi.mocked(api.patch)

  const doneDocsResponse = {
    docs: [
      {
        path: 'docs/spec/half-done.md',
        filename: 'half-done.md',
        title: 'half done spec',
        status: 'complete',
        created_at: '2026-07-01T00:00:00Z',
        promoted_at: '2026-07-02T00:00:00Z',
        body: '## Acceptance criteria\n- [x] first thing works\n- [ ] second thing works\n- [ ] third thing works',
        acceptance_criteria: [
          { text: 'first thing works', checked: true },
          { text: 'second thing works', checked: false },
          { text: 'third thing works', checked: false },
        ],
        task_summary: { total: 3, open: 0, closed: 3 },
        // →2955: the backend always attaches these when a done spec still
        // has unchecked boxes, so the fixture mirrors the real payload.
        ac_open_count: 2,
        status_warning: 'Marked done, but 2 checkboxes are still unchecked in the spec file.',
      },
      {
        path: 'docs/spec/all-done.md',
        filename: 'all-done.md',
        title: 'all done spec',
        status: 'complete',
        created_at: '2026-07-01T00:00:00Z',
        promoted_at: '2026-07-02T00:00:00Z',
        body: '## Acceptance criteria\n- [x] alpha works\n- [x] beta works',
        acceptance_criteria: [
          { text: 'alpha works', checked: true },
          { text: 'beta works', checked: true },
        ],
        task_summary: { total: 2, open: 0, closed: 2 },
      },
    ],
  }

  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') return Promise.resolve(doneDocsResponse)
      if (path === '/specs/templates') return Promise.resolve({ templates: [] })
      if (path.includes('/tasks')) return Promise.resolve({ tasks: [] })
      return Promise.resolve({})
    })
    mockedApiPatch.mockResolvedValue({ ok: true })
  })

  async function expandCard(title: string) {
    // Done specs live behind the Completed specs button on the Specs tab (→2624).
    switchToSpecsTab()
    fireEvent.click(await screen.findByTestId('show-history-button'))
    await waitFor(() => {
      expect(screen.getByText(title)).toBeInTheDocument()
    })
    const cards = screen.getAllByTestId('spec-card')
    const card = cards.find((c) => c.textContent?.includes(title))!
    fireEvent.click(card)
    await waitFor(() => {
      expect(screen.getByTestId('spec-detail')).toBeInTheDocument()
    })
    return card
  }

  // →2232 / Release 1E: done-with-unchecked and fully-done guidance now lives
  // inside the unified SpecDeliveryPanel card with zero competing page banners.
  it('shows done-with-unchecked info inside unified delivery card, not the fully-done state, when criteria remain (→2232)', async () => {
    renderSpecs()
    await expandCard('half done spec')

    const panel = screen.getByTestId('spec-delivery-panel')
    const info = screen.getByTestId('done-unchecked-info')
    expect(panel).toContainElement(info)
    expect(screen.getAllByTestId('done-unchecked-info')).toHaveLength(1)
    expect(screen.queryByTestId('spec-fully-done')).toBeNull()

    // The unchecked criteria are listed as information.
    expect(info.textContent).toContain('second thing works')
    expect(info.textContent).toContain('third thing works')
    expect(info.textContent).not.toContain('first thing works')
  })

  it('shows the fully-done state inside unified delivery card only when all criteria are checked (→2232)', async () => {
    renderSpecs()
    await expandCard('all done spec')

    const panel = screen.getByTestId('spec-delivery-panel')
    const doneEl = screen.getByTestId('spec-fully-done')
    expect(panel).toContainElement(doneEl)
    expect(screen.getAllByTestId('spec-fully-done')).toHaveLength(1)
    expect(screen.queryByTestId('done-unchecked-info')).toBeNull()
  })

  // →2966: the local "N unconfirmed" chip merged into the API-driven
  // status warning (→2959). Same scenario as the old →2232 chip test:
  // the collapsed card carries the unchecked-count indicator only for
  // done-with-unchecked, and there is exactly one such indicator.
  it('collapsed card shows one unchecked-count warning only for done-with-unchecked (→2232, →2966)', async () => {
    renderSpecs()
    switchToSpecsTab()
    fireEvent.click(await screen.findByTestId('show-history-button'))
    await waitFor(() => {
      expect(screen.getByText('half done spec')).toBeInTheDocument()
    })
    const cards = screen.getAllByTestId('spec-card')
    const halfCard = cards.find((c) => c.textContent?.includes('half done spec'))!
    const allCard = cards.find((c) => c.textContent?.includes('all done spec'))!

    const warning = halfCard.querySelector('[data-testid="spec-status-warning"]')
    expect(warning).not.toBeNull()
    expect(warning!.textContent).toContain('2')
    expect(allCard.querySelector('[data-testid="spec-status-warning"]')).toBeNull()

    // The superseded local chip is gone: one warning per contradicted
    // spec, page-wide, not two.
    expect(document.querySelector('[data-testid="done-unchecked-chip"]')).toBeNull()
    expect(screen.getAllByTestId('spec-status-warning')).toHaveLength(1)
  })

  // →2234: information, never a refusal. The spec still reads as Done.
  it('stage chip still says Done even with unchecked criteria (→2234)', async () => {
    renderSpecs()
    switchToSpecsTab()
    fireEvent.click(await screen.findByTestId('show-history-button'))
    await waitFor(() => {
      expect(screen.getByText('half done spec')).toBeInTheDocument()
    })
    const cards = screen.getAllByTestId('spec-card')
    const halfCard = cards.find((c) => c.textContent?.includes('half done spec'))!
    const chip = halfCard.querySelector('[data-testid="stage-chip"]')
    expect(chip).not.toBeNull()
    expect(chip!.textContent).toBe('Done')
  })

  // →2233: the review step lets the person tick the criteria they confirm.
  it('review step renders one tickable checkbox per criterion (→2233)', async () => {
    renderSpecs()
    await expandCard('half done spec')

    const review = screen.getByTestId('criteria-review')
    expect(review).toBeInTheDocument()
    const boxes = screen.getAllByTestId('criteria-review-checkbox') as HTMLInputElement[]
    expect(boxes).toHaveLength(3)
    expect(boxes[0].checked).toBe(true)
    expect(boxes[1].checked).toBe(false)
    expect(boxes[2].checked).toBe(false)
  })

  it('ticking a criterion PATCHes /criteria and leaves the rest unchecked (→2233)', async () => {
    renderSpecs()
    await expandCard('half done spec')

    const boxes = screen.getAllByTestId('criteria-review-checkbox') as HTMLInputElement[]
    fireEvent.click(boxes[1])

    await waitFor(() => {
      expect(mockedApiPatch).toHaveBeenCalledWith(
        '/specs/docs/spec/half-done.md/criteria',
        { text: 'second thing works', checked: true }
      )
    })
    // Exactly one PATCH: the untouched third criterion stays unchecked.
    expect(mockedApiPatch).toHaveBeenCalledTimes(1)
    await waitFor(() => {
      const after = screen.getAllByTestId('criteria-review-checkbox') as HTMLInputElement[]
      expect(after[1].checked).toBe(true)
      expect(after[2].checked).toBe(false)
    })
  })
})

// →2601: completed specs offer "Resume from end", which pre-loads the last
// step's output into the chat input (via the store's chatPrefill, the same
// cross-route mechanism the What's Next buttons use) and opens the chat.
describe('→2601: Resume from end on completed specs', () => {
  const completedSpec = {
    path: 'docs/spec/settings-page.md',
    filename: 'settings-page.md',
    title: 'settings page',
    status: 'complete',
    journey_id: 'jrn-resume1',
    created_at: '2026-01-05T00:00:00Z',
    promoted_at: '2026-01-10T00:00:00Z',
    body: '- [x] user preferences\n- [x] theme toggle',
    task_summary: { total: 2, open: 0, closed: 2 },
    acceptance_criteria: [
      { text: 'user preferences', checked: true },
      { text: 'theme toggle', checked: true },
    ],
  }

  beforeEach(() => {
    vi.clearAllMocks()
    useAppStore.setState({ chatPrefill: null, chatOpen: false })
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') return Promise.resolve({ docs: [completedSpec] })
      if (path === '/specs/templates') return Promise.resolve({ templates: [] })
      if (path.startsWith('/activity')) return Promise.resolve({
        events: [
          {
            timestamp: '2026-07-09T01:30:00+00:00',
            event: 'spec_journey_complete',
            label: 'Journey completed',
            detail: 'spec_path=docs/spec/settings-page.md completed_at=2026-07-09T01:30:00+00:00 last_agent=spec-settings-page-42 task_count=2',
            journey_id: 'jrn-resume1',
          },
        ],
      })
      if (path.includes('/transcript-tail')) return Promise.resolve({
        lines: ['I finished the settings page.', 'Final output: preferences persisted to settings.json'],
      })
      if (path.includes('/tasks')) return Promise.resolve({ tasks: [] })
      return Promise.resolve({})
    })
  })

  async function expandCompletedCard() {
    renderSpecs()
    // Done specs live behind the Completed specs button on the Specs tab (→2624).
    switchToSpecsTab()
    fireEvent.click(await screen.findByTestId('show-history-button'))
    await waitFor(() => expect(screen.getByText('settings page')).toBeInTheDocument())
    const cards = screen.getAllByTestId('spec-card')
    const card = cards.find(c => c.textContent?.includes('settings page'))!
    fireEvent.click(card)
    await waitFor(() => expect(screen.getByTestId('spec-detail')).toBeInTheDocument())
  }

  it('shows a Resume from end button on completed specs', async () => {
    await expandCompletedCard()
    expect(screen.getByTestId('resume-from-end-button')).toBeInTheDocument()
  })

  it('clicking Resume pre-loads the last step output into chat and opens it', async () => {
    await expandCompletedCard()
    fireEvent.click(screen.getByTestId('resume-from-end-button'))

    await waitFor(() => {
      const prefill = useAppStore.getState().chatPrefill
      expect(prefill).toBeTruthy()
      expect(prefill).toContain('Final output: preferences persisted to settings.json')
    })
    expect(useAppStore.getState().chatOpen).toBe(true)
    // The journey feed identified the final agent; its transcript is the output.
    expect(mockedApiGet).toHaveBeenCalledWith(expect.stringContaining('journey_id=jrn-resume1'))
    expect(mockedApiGet).toHaveBeenCalledWith(expect.stringContaining('/agents/spec-settings-page-42/transcript-tail'))
  })

  it('falls back to a plain resume message when the spec has no journey', async () => {
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') return Promise.resolve({ docs: [{ ...completedSpec, journey_id: undefined }] })
      if (path === '/specs/templates') return Promise.resolve({ templates: [] })
      if (path.includes('/tasks')) return Promise.resolve({ tasks: [] })
      return Promise.resolve({})
    })
    await expandCompletedCard()
    fireEvent.click(screen.getByTestId('resume-from-end-button'))

    await waitFor(() => {
      expect(useAppStore.getState().chatPrefill).toContain('settings page')
    })
    expect(useAppStore.getState().chatOpen).toBe(true)
  })
})

// →2624: done specs live behind a history button. The default tabs only
// show work that is not done, so "All" adds up to Draft + Ready +
// In Progress, the same set the sidebar badge counts (→2623).
describe('→2624: done specs behind the history button', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') return Promise.resolve(mockDocsResponse)
      if (path === '/specs/templates') return Promise.resolve({ templates: [] })
      if (path.includes('/tasks')) return Promise.resolve({ tasks: [] })
      return Promise.resolve({})
    })
    mockedApiPost.mockResolvedValue({ result: 'ok', task_ids: [] })
  })

  it('All tab excludes done specs and shows only draft + ready + in progress', async () => {
    renderSpecs()
    await waitFor(() => expect(screen.getByText('auth system')).toBeInTheDocument())
    // The done spec is hidden from the default All view.
    expect(screen.queryByText('settings page')).not.toBeInTheDocument()
    // All = draft + ready + in progress: 3 cards, not 4.
    expect(screen.getAllByTestId('spec-card')).toHaveLength(3)
  })

  it('the Done filter tab is gone from the tab row', async () => {
    renderSpecs()
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalledWith('/specs'))
    expect(screen.queryByTestId('stage-filter-complete')).not.toBeInTheDocument()
  })

  it('Completed specs toggles done specs on and off', async () => {
    renderSpecs()
    await waitFor(() => expect(screen.getByText('auth system')).toBeInTheDocument())
    switchToSpecsTab()
    const btn = screen.getByTestId('show-history-button')
    expect(btn.textContent).toContain('Completed specs')
    expect(btn).toHaveAttribute('aria-pressed', 'false')

    fireEvent.click(btn)
    await waitFor(() => expect(screen.getByText('settings page')).toBeInTheDocument())
    // Only done specs render while history is shown.
    expect(screen.queryByText('auth system')).not.toBeInTheDocument()
    // The same button now shows active state.
    expect(btn.textContent).toContain('Completed specs')
    expect(btn).toHaveAttribute('aria-pressed', 'true')

    fireEvent.click(btn)
    await waitFor(() => expect(screen.getByText('auth system')).toBeInTheDocument())
    expect(screen.queryByText('settings page')).not.toBeInTheDocument()
    expect(btn).toHaveAttribute('aria-pressed', 'false')
  })

  it('deep link (?focus=) to a done spec opens the Completed specs view automatically', async () => {
    render(
      <MemoryRouter initialEntries={['/specs?focus=docs%2Fspec%2Fsettings-page.md']}>
        <Specs />
      </MemoryRouter>
    )
    await waitFor(() => expect(screen.getByText('settings page')).toBeInTheDocument())
    expect(screen.getByTestId('show-history-button')).toHaveAttribute('aria-pressed', 'true')
  })

  it('deep link (?expand=) to a done spec opens Completed specs and expands it', async () => {
    render(
      <MemoryRouter initialEntries={['/specs?expand=docs%2Fspec%2Fsettings-page.md']}>
        <Specs />
      </MemoryRouter>
    )
    await waitFor(() => expect(screen.getByText('settings page')).toBeInTheDocument())
    await waitFor(() => expect(screen.getByTestId('spec-detail')).toBeInTheDocument())
    expect(screen.getByTestId('show-history-button')).toHaveAttribute('aria-pressed', 'true')
  })
})

// →2959: since →2955 the backend enriches any done spec whose file still has
// unchecked boxes with ac_open_count and a ready-to-show status_warning
// sentence. The page shows that sentence verbatim on the card. It informs,
// never blocks: specs without the field render exactly as before.
describe('→2959: API status warning on done specs', () => {
  const warningDocsResponse = {
    docs: [
      {
        path: 'docs/spec/contradicted.md',
        filename: 'contradicted.md',
        title: 'contradicted spec',
        status: 'complete',
        created_at: '2026-07-01T00:00:00Z',
        promoted_at: '2026-07-02T00:00:00Z',
        body: '## Acceptance criteria\n- [x] first thing works\n- [ ] second thing works\n- [ ] third thing works',
        acceptance_criteria: [
          { text: 'first thing works', checked: true },
          { text: 'second thing works', checked: false },
          { text: 'third thing works', checked: false },
        ],
        task_summary: { total: 3, open: 0, closed: 3 },
        ac_open_count: 2,
        status_warning: 'Marked done, but 2 checkboxes are still unchecked in the spec file.',
      },
      {
        path: 'docs/spec/clean-done.md',
        filename: 'clean-done.md',
        title: 'clean done spec',
        status: 'complete',
        created_at: '2026-07-01T00:00:00Z',
        promoted_at: '2026-07-02T00:00:00Z',
        body: '## Acceptance criteria\n- [x] alpha works\n- [x] beta works',
        acceptance_criteria: [
          { text: 'alpha works', checked: true },
          { text: 'beta works', checked: true },
        ],
        task_summary: { total: 2, open: 0, closed: 2 },
      },
    ],
  }

  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') return Promise.resolve(warningDocsResponse)
      if (path === '/specs/templates') return Promise.resolve({ templates: [] })
      if (path.includes('/tasks')) return Promise.resolve({ tasks: [] })
      return Promise.resolve({})
    })
  })

  it('shows the API status_warning sentence verbatim, in warning styling', async () => {
    renderSpecs()
    // Done specs live behind the Completed specs button on the Specs tab (→2624).
    switchToSpecsTab()
    fireEvent.click(await screen.findByTestId('show-history-button'))
    await waitFor(() => expect(screen.getByText('contradicted spec')).toBeInTheDocument())
    const cards = screen.getAllByTestId('spec-card')
    const card = cards.find((c) => c.textContent?.includes('contradicted spec'))!
    const warning = card.querySelector('[data-testid="spec-status-warning"]')
    expect(warning).not.toBeNull()
    expect(warning!.textContent).toBe(
      'Marked done, but 2 checkboxes are still unchecked in the spec file.'
    )
    // Amber styling, the same family the old done-unchecked-chip used
    // before →2966 merged it into this note.
    expect(warning!.className).toMatch(/amber/)
  })

  it('renders no warning for a spec without the field', async () => {
    renderSpecs()
    switchToSpecsTab()
    fireEvent.click(await screen.findByTestId('show-history-button'))
    await waitFor(() => expect(screen.getByText('clean done spec')).toBeInTheDocument())
    const cards = screen.getAllByTestId('spec-card')
    const cleanCard = cards.find((c) => c.textContent?.includes('clean done spec'))!
    expect(cleanCard.querySelector('[data-testid="spec-status-warning"]')).toBeNull()
    // The whole page carries exactly one warning: the contradicted spec's.
    expect(screen.getAllByTestId('spec-status-warning')).toHaveLength(1)
  })
})

describe('→3107: Specs History shows all completed specs across statuses and directories', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
  })

  it('places every completed status synonym into History even when stage lags, keeping active tabs clean', async () => {
    const mixedResponse = {
      docs: [
        {
          path: '~/.youros/drafts/active-draft.md',
          filename: 'active-draft.md',
          title: 'Active Draft Item',
          status: 'draft',
          stage: 'draft',
          created_at: '2026-07-10T00:00:00Z',
          promoted_at: '',
          body: '- [ ] pending',
          acceptance_criteria: [{ text: 'pending', checked: false }],
        },
        {
          path: '~/.youros/specs/active-ready.md',
          filename: 'active-ready.md',
          title: 'Active Ready Item',
          status: 'ready',
          stage: 'ready',
          created_at: '2026-07-10T00:00:00Z',
          promoted_at: '2026-07-10T01:00:00Z',
          body: '- [ ] pending',
          acceptance_criteria: [{ text: 'pending', checked: false }],
        },
        ...[
          { status: 'complete', stage: 'complete', dir: '~/.youros/specs', slug: 's-complete', title: 'Finished Complete Spec' },
          { status: 'completed', stage: undefined, dir: '~/.youros/specs', slug: 's-completed', title: 'Finished Completed Spec' },
          { status: 'done', stage: 'draft', dir: '~/.youros/specs', slug: 's-done', title: 'Finished Done Spec' },
          { status: 'shipped', stage: 'ready', dir: '~/.youros/specs/archive', slug: 's-shipped', title: 'Finished Shipped Spec' },
          { status: 'implemented', stage: undefined, dir: 'docs/spec', slug: 's-implemented', title: 'Finished Implemented Spec' },
          { status: 'closed', stage: undefined, dir: 'docs/specs', slug: 's-closed', title: 'Finished Closed Spec' },
          { status: 'archived', stage: 'draft', dir: '~/.youros/specs/archive', slug: 's-archived', title: 'Finished Archived Spec' },
        ].map((item, idx) => ({
          path: `${item.dir}/${item.slug}.md`,
          filename: `${item.slug}.md`,
          title: item.title,
          status: item.status,
          stage: item.stage,
          created_at: `2026-06-0${idx + 1}T00:00:00Z`,
          promoted_at: `2026-06-1${idx}T00:00:00Z`,
          body: '## Problem\nSolved.',
          acceptance_criteria: [],
        })),
      ],
    }

    mockedApiGet.mockImplementation((reqPath: string) => {
      if (reqPath === '/specs') return Promise.resolve(mixedResponse)
      if (reqPath === '/specs/templates') return Promise.resolve({ templates: [] })
      if (reqPath.includes('/tasks')) return Promise.resolve({ tasks: [] })
      return Promise.resolve({})
    })

    renderSpecs()
    await waitFor(() => expect(screen.getByText('Active Ready Item')).toBeInTheDocument())

    // Only the 2 active specs appear in the All view; none of the 7 completed ones leak.
    expect(screen.getAllByTestId('spec-card')).toHaveLength(2)
    expect(screen.queryByText('Finished Done Spec')).not.toBeInTheDocument()
    expect(screen.queryByText('Finished Shipped Spec')).not.toBeInTheDocument()

    switchToSpecsTab()
    const historyBtn = screen.getByTestId('show-history-button')
    expect(historyBtn.textContent).toContain('7')

    fireEvent.click(historyBtn)
    await waitFor(() => expect(screen.getByText('Finished Archived Spec')).toBeInTheDocument())

    const historyCards = screen.getAllByTestId('spec-card')
    expect(historyCards).toHaveLength(7)
    for (const card of historyCards) {
      const chip = card.querySelector('[data-testid="stage-chip"]')
      expect(chip?.textContent).toBe('Done')
    }
  })

  it('renders 30 completed specs with no cap, sorted newest first, and supports history search', async () => {
    const manyDoneDocs = Array.from({ length: 30 }, (_, idx) => {
      const day = String(idx + 1).padStart(2, '0')
      return {
        path: `~/.youros/specs/archive/2026-06-${day}T120000Z-spec-${day}.md`,
        filename: `2026-06-${day}T120000Z-spec-${day}.md`,
        title: idx === 14 ? 'Discord Connected Bridge' : `Historical Spec ${day}`,
        spec_id: `S${String(idx + 100)}`,
        status: 'complete',
        stage: 'complete',
        created_at: `2026-06-${day}T10:00:00Z`,
        promoted_at: `2026-06-${day}T12:00:00Z`,
        body: '- [x] Verified',
        acceptance_criteria: [{ text: 'Verified', checked: true }],
      }
    })

    mockedApiGet.mockImplementation((reqPath: string) => {
      if (reqPath === '/specs') return Promise.resolve({ docs: manyDoneDocs })
      if (reqPath === '/specs/templates') return Promise.resolve({ templates: [] })
      if (reqPath.includes('/tasks')) return Promise.resolve({ tasks: [] })
      return Promise.resolve({})
    })

    renderSpecs()
    switchToSpecsTab()
    const historyBtn = await screen.findByTestId('show-history-button')
    await waitFor(() => expect(historyBtn.textContent).toContain('30'))

    fireEvent.click(historyBtn)
    await waitFor(() => expect(screen.getAllByTestId('spec-card')).toHaveLength(30))

    // Sorted newest promoted_at first: day 30 precedes day 01
    const cardsBeforeFilter = screen.getAllByTestId('spec-card')
    expect(cardsBeforeFilter[0].textContent).toContain('Historical Spec 30')
    expect(cardsBeforeFilter[29].textContent).toContain('Historical Spec 01')

    // Search filters by title and spec_id while keeping input mounted on zero matches
    const searchInput = screen.getByTestId('history-search-input') as HTMLInputElement
    fireEvent.change(searchInput, { target: { value: 'Discord Connected' } })
    expect(screen.getAllByTestId('spec-card')).toHaveLength(1)
    expect(screen.getByText('Discord Connected Bridge')).toBeInTheDocument()

    fireEvent.change(searchInput, { target: { value: 'S129' } })
    expect(screen.getAllByTestId('spec-card')).toHaveLength(1)
    expect(screen.getByText('Historical Spec 30')).toBeInTheDocument()

    fireEvent.change(searchInput, { target: { value: 'nonexistent-query-xyz' } })
    expect(screen.queryAllByTestId('spec-card')).toHaveLength(0)
    expect(screen.getByTestId('history-search-input')).toBeInTheDocument()

    fireEvent.change(searchInput, { target: { value: '' } })
    expect(screen.getAllByTestId('spec-card')).toHaveLength(30)
  })
})

describe('Specs cross-session delivery sync and receipt polish', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText: vi.fn().mockResolvedValue(undefined) },
    })
  })

  it('does not render ReceiptPanel or Missing Proof while building with only open tasks, showing calm neutral note instead', async () => {
    mockedApiGet.mockImplementation((reqPath: string) => {
      if (reqPath === '/specs') {
        return Promise.resolve({
          docs: [
            {
              path: 'docs/spec/active-build.md',
              filename: 'active-build.md',
              title: 'Active Build Spec',
              spec_id: 'S055',
              status: 'in-progress',
              created_at: '2026-12-25T10:00:00Z',
              promoted_at: '2026-12-25T10:05:00Z',
              body: '- [ ] Build step one',
              task_ids: ['t-open-1'],
              task_summary: { total: 2, open: 2, closed: 0 },
            },
          ],
        })
      }
      if (reqPath === '/specs/templates') return Promise.resolve({ templates: [] })
      if (reqPath.includes('/tasks') && !reqPath.includes('/receipt')) {
        return Promise.resolve({
          tasks: [
            { id: 't-open-1', title: 'Task 1', status: 'open', assigned_agent: 'builder-1' },
            { id: 't-open-2', title: 'Task 2', status: 'open', assigned_agent: 'builder-2' },
          ],
        })
      }
      if (reqPath.includes('/receipt')) {
        return Promise.resolve({
          verified: false,
          commits: [],
          diff_stat: '',
          changed_files: [],
          trace_linked: false,
          test_runs: [],
          missing_reasons: ['No commits found'],
        })
      }
      return Promise.resolve({})
    })

    renderSpecs()
    const card = await screen.findByText('Active Build Spec')
    fireEvent.click(card.closest('[data-testid="spec-card"]')!)

    await waitFor(() => {
      expect(screen.getByTestId('receipt-waiting-note')).toBeInTheDocument()
    })
    expect(screen.getByTestId('receipt-waiting-note')).toHaveTextContent(
      'Waiting for first commit and test run from builder agents.'
    )
    expect(screen.queryByText('Missing Proof')).not.toBeInTheDocument()
    expect(screen.queryByTestId('receipt-panel')).not.toBeInTheDocument()
  })

  it('renders ReceiptPanel once at least one linked task is closed', async () => {
    mockedApiGet.mockImplementation((reqPath: string) => {
      if (reqPath === '/specs') {
        return Promise.resolve({
          docs: [
            {
              path: 'docs/spec/partial-build.md',
              filename: 'partial-build.md',
              title: 'Partial Build Spec',
              spec_id: 'S056',
              status: 'in-progress',
              created_at: '2026-12-25T10:00:00Z',
              promoted_at: '2026-12-25T10:05:00Z',
              body: '- [x] Step one\n- [ ] Step two',
              task_ids: ['t-closed-1', 't-open-2'],
              task_summary: { total: 2, open: 1, closed: 1 },
            },
          ],
        })
      }
      if (reqPath === '/specs/templates') return Promise.resolve({ templates: [] })
      if (reqPath.includes('/tasks') && !reqPath.includes('/receipt')) {
        return Promise.resolve({
          tasks: [
            { id: 't-closed-1', title: 'Task 1', status: 'closed', assigned_agent: 'builder-1' },
            { id: 't-open-2', title: 'Task 2', status: 'open', assigned_agent: 'builder-2' },
          ],
        })
      }
      if (reqPath.includes('/receipt') && !reqPath.includes('/by-id/')) {
        return Promise.resolve({
          verified: true,
          commits: [{ sha: 'aaaa1111bbbb2222', short_sha: 'aaaa111', subject: 'Done', timestamp: '2026-12-25T11:00:00Z' }],
          diff_stat: '1 file changed',
          changed_files: ['a.ts'],
          trace_linked: true,
          test_runs: [{ command: 'vitest', exit_code: 0, timestamp: '2026-12-25T11:01:00Z' }],
          missing_reasons: [],
        })
      }
      return Promise.resolve({})
    })

    renderSpecs()
    const card = await screen.findByText('Partial Build Spec')
    fireEvent.click(card.closest('[data-testid="spec-card"]')!)

    await waitFor(() => {
      expect(screen.getByTestId('receipt-status-verified')).toBeInTheDocument()
    })
    expect(screen.queryByTestId('receipt-waiting-note')).not.toBeInTheDocument()
  })

  it('displays canonical repo basename pill and Ready for review badge on spec cards', async () => {
    mockedApiGet.mockImplementation((reqPath: string) => {
      if (reqPath === '/specs') {
        return Promise.resolve({
          docs: [
            {
              path: 'docs/spec/review-spec.md',
              filename: 'review-spec.md',
              title: 'Ready Review Spec',
              spec_id: 'S060',
              status: 'in-progress',
              repo_path: '/Users/dev/code/storefront',
              target_branch: 'main',
              delivery_state: 'ready_for_review',
              created_at: '2026-12-25T10:00:00Z',
              promoted_at: '2026-12-25T10:05:00Z',
              body: '- [ ] Verified',
            },
            {
              path: 'docs/spec/done-spec.md',
              filename: 'done-spec.md',
              title: 'Completed Repo Spec',
              spec_id: 'S061',
              status: 'complete',
              repo_path: '/Users/dev/code/web-app',
              delivery_state: 'merged',
              created_at: '2026-12-25T09:00:00Z',
              promoted_at: '2026-12-25T09:05:00Z',
              body: '- [x] Done',
            },
          ],
        })
      }
      if (reqPath === '/specs/templates') return Promise.resolve({ templates: [] })
      if (reqPath.includes('/tasks')) return Promise.resolve({ tasks: [] })
      return Promise.resolve({})
    })

    renderSpecs()
    await waitFor(() => expect(screen.getByText('Ready Review Spec')).toBeInTheDocument())

    const repoPill = screen.getByTestId('spec-repo-pill')
    expect(repoPill).toHaveTextContent('storefront')
    const deliveryBadge = screen.getByTestId('spec-delivery-state-badge')
    expect(deliveryBadge).toHaveTextContent('Ready for review')
    expect(deliveryBadge.className).toContain('bg-amber-50')
    expect(deliveryBadge.className).toContain('text-amber-800')

    // Completed spec in history should NOT show Ready for review badge
    switchToSpecsTab()
    fireEvent.click(screen.getByTestId('show-history-button'))
    await waitFor(() => expect(screen.getByText('Completed Repo Spec')).toBeInTheDocument())
    expect(screen.getByTestId('spec-repo-pill')).toHaveTextContent('web-app')
    expect(screen.queryByTestId('spec-delivery-state-badge')).not.toBeInTheDocument()
  })

  it('opens Import from plan modal, lists plans with Already tracked badge, and imports a plan via POST /specs/from-plan', async () => {
    mockedApiGet.mockImplementation((reqPath: string) => {
      if (reqPath === '/specs') return Promise.resolve({ docs: [] })
      if (reqPath === '/specs/templates') return Promise.resolve({ templates: [] })
      if (reqPath === '/specs/plans') {
        return Promise.resolve({
          plans: [
            {
              filename: '2026-12-25-tracked-plan.md',
              path: '/Users/dev/.youros/plans/2026-12-25-tracked-plan.md',
              title: 'Tracked Plan',
              already_tracked_spec_id: 'S019',
            },
            {
              filename: '2026-12-25-new-plan.md',
              path: '/Users/dev/.youros/plans/2026-12-25-new-plan.md',
              title: 'Fresh Architecture Plan',
            },
          ],
        })
      }
      return Promise.resolve({})
    })
    mockedApiPost.mockResolvedValue({
      spec_id: 'S077',
      path: '/Users/dev/.youros/specs/2026-12-25-fresh-architecture-plan.md',
    })

    renderSpecs()
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalledWith('/specs'))

    fireEvent.click(screen.getByTestId('import-menu-button'))
    fireEvent.click(screen.getByTestId('import-from-plan-button'))

    await waitFor(() => {
      expect(mockedApiGet).toHaveBeenCalledWith('/specs/plans')
      expect(screen.getByTestId('import-from-plan-modal')).toBeInTheDocument()
    })

    expect(screen.getByText('Tracked Plan')).toBeInTheDocument()
    expect(screen.getByText('Already tracked (S019)')).toBeInTheDocument()
    expect(screen.getByText('Fresh Architecture Plan')).toBeInTheDocument()

    const importButtons = screen.getAllByTestId('import-plan-submit')
    expect(importButtons).toHaveLength(1)
    fireEvent.click(importButtons[0])

    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith(
        '/specs/from-plan',
        expect.objectContaining({
          plan_path: '/Users/dev/.youros/plans/2026-12-25-new-plan.md',
        })
      )
    })
  })

  it('SpecBody renders headings and bold text with light-mode readable contrast classes', () => {
    const { container } = render(
      <SpecBody body={'# Top Heading\n## Sub Heading\nParagraph with **bold text** here.'} />
    )
    const h2 = container.querySelector('h2')
    const h3 = container.querySelector('h3')
    const strong = container.querySelector('strong')
    expect(h2?.className).toContain('text-slate-900')
    expect(h2?.className).toContain('dark:text-white')
    expect(h3?.className).toContain('text-slate-900')
    expect(h3?.className).toContain('dark:text-white')
    expect(strong?.className).toContain('text-slate-900')
    expect(strong?.className).toContain('dark:text-white')
  })

  it('does not trigger a runaway HTTP flood when polling linked tasks during a build and stops once tasks close', async () => {
    vi.useFakeTimers()
    try {
      let tasksCalls = 0
      let taskStatus = 'open'
      mockedApiGet.mockImplementation((reqPath: string) => {
        if (reqPath === '/specs') {
          return Promise.resolve({
            docs: [
              {
                path: 'docs/spec/auth-system.md',
                filename: 'auth-system.md',
                title: 'auth system',
                status: 'spec',
                created_at: '2026-03-15T00:00:00Z',
                promoted_at: '2026-03-20T00:00:00Z',
                body: '## Overview\n- [ ] sign in flow',
                acceptance_criteria: [{ text: 'sign in flow', checked: false }],
                task_summary: { total: 1, open: 1, closed: 0 },
              },
            ],
          })
        }
        if (reqPath === '/specs/templates') return Promise.resolve({ templates: [] })
        if (reqPath.includes('spawn-preflight')) return Promise.resolve({ conflicts: [] })
        if (reqPath.includes('/tasks')) {
          tasksCalls += 1
          return Promise.resolve({
            tasks: [{ id: 't1', title: 'sign in flow', status: taskStatus }],
            claims: [],
          })
        }
        return Promise.resolve({})
      })
      mockedApiPost.mockResolvedValue({ agents: ['agent-1'], message: 'Build started' })

      const { unmount } = renderSpecs()
      await act(() => vi.advanceTimersByTimeAsync(50))

      const cards = screen.getAllByTestId('spec-card')
      const authCard = cards.find(c => c.textContent?.includes('auth system'))!
      fireEvent.click(authCard)
      await act(() => vi.advanceTimersByTimeAsync(50))

      tasksCalls = 0
      fireEvent.click(screen.getByText('Build it'))
      await vi.advanceTimersByTimeAsync(100)

      // Immediate kick + 500ms follow-up + 2000ms ticks over 4.5s -> strictly bounded (never 20+ runaway requests)
      await vi.advanceTimersByTimeAsync(4500)
      expect(tasksCalls).toBeGreaterThanOrEqual(2)
      expect(tasksCalls).toBeLessThanOrEqual(6)

      // Flip task to closed; next tick observes allClosed and stops the timer
      taskStatus = 'closed'
      await vi.advanceTimersByTimeAsync(2500)
      const callsAfterClose = tasksCalls
      await vi.advanceTimersByTimeAsync(6000)
      expect(tasksCalls).toBe(callsAfterClose)

      unmount()
    } finally {
      vi.useRealTimers()
    }
  })
})

describe('Unified Plans view', () => {
  const mockLocalPlans = [
    {
      filename: '2026-04-12-plans-view.md',
      path: '/workspace/repo/plans/2026-04-12-plans-view.md',
      title: 'Unified Plans View Rollout',
      modified_at: '2026-04-12T11:00:00Z',
      plan_type: 'local_plan',
      body: '## Goal\nBring specs, task plans, and local plans together.',
      already_tracked_spec_id: null,
    },
  ]

  const mockTaskPlans = [
    {
      filename: 'plan-fix-login.md',
      path: 'transcripts/plan-fix-login.md',
      title: 'Fix login redirect loop',
      modified_at: '2026-04-12T10:00:00Z',
      plan_type: 'task_plan',
      body: '## Steps\n- Inspect auth middleware\n- Add regression test',
      already_tracked_spec_id: null,
    },
  ]

  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') return Promise.resolve(mockDocsResponse)
      if (path === '/specs/plans?include_all=true') {
        return Promise.resolve({ plans: mockLocalPlans, task_plans: mockTaskPlans })
      }
      if (path === '/specs/templates') return Promise.resolve({ templates: [] })
      if (path.includes('/tasks')) return Promise.resolve({ tasks: [] })
      return Promise.resolve({})
    })
    mockedApiPost.mockResolvedValue({ spec_id: 'SPEC-042', path: 'docs/spec/unified-plans.md' })
  })

  it('renders plan-type filter tabs and filters Specs, Task plans, and Local plans cleanly', async () => {
    renderSpecs()

    await waitFor(() => {
      expect(screen.getByText('onboarding flow')).toBeInTheDocument()
      expect(screen.getByText('Fix login redirect loop')).toBeInTheDocument()
      expect(screen.getByText('Unified Plans View Rollout')).toBeInTheDocument()
    })

    expect(screen.getByTestId('plan-type-filter-all')).toBeInTheDocument()
    expect(screen.getByTestId('plan-type-filter-specs')).toBeInTheDocument()
    expect(screen.getByTestId('plan-type-filter-task_plans')).toBeInTheDocument()
    expect(screen.getByTestId('plan-type-filter-local_plans')).toBeInTheDocument()

    // Filter to Specs only
    fireEvent.click(screen.getByTestId('plan-type-filter-specs'))
    expect(screen.getByText('onboarding flow')).toBeInTheDocument()
    expect(screen.queryByText('Fix login redirect loop')).not.toBeInTheDocument()
    expect(screen.queryByText('Unified Plans View Rollout')).not.toBeInTheDocument()

    // Filter to Task plans only
    fireEvent.click(screen.getByTestId('plan-type-filter-task_plans'))
    expect(screen.getByText('Fix login redirect loop')).toBeInTheDocument()
    expect(screen.queryByText('onboarding flow')).not.toBeInTheDocument()
    expect(screen.queryByText('Unified Plans View Rollout')).not.toBeInTheDocument()

    // Filter to Local plans only
    fireEvent.click(screen.getByTestId('plan-type-filter-local_plans'))
    expect(screen.getByText('Unified Plans View Rollout')).toBeInTheDocument()
    expect(screen.queryByText('onboarding flow')).not.toBeInTheDocument()
    expect(screen.queryByText('Fix login redirect loop')).not.toBeInTheDocument()
  })

  it('renders distinct plan-type icons, expandable markdown body, overflow menu Track as Spec, and direct title click to Workspace', async () => {
    function ChatLocationProbe() {
      const loc = useLocation()
      return <div data-testid="chat-route-probe">{`${loc.pathname}${loc.search}`}</div>
    }

    render(
      <MemoryRouter initialEntries={['/specs']}>
        <Routes>
          <Route path="/specs" element={<Specs />} />
          <Route path="/chat" element={<ChatLocationProbe />} />
        </Routes>
      </MemoryRouter>
    )

    await waitFor(() => {
      expect(screen.getByText('Fix login redirect loop')).toBeInTheDocument()
      expect(screen.getByText('Unified Plans View Rollout')).toBeInTheDocument()
    })

    // Distinct non-clashing icons replace repeated pill badges
    expect(screen.queryAllByTestId('plan-type-badge')).toHaveLength(0)
    expect(screen.getAllByTestId('plan-type-icon-spec').length).toBeGreaterThan(0)
    expect(screen.getByTestId('plan-type-icon-task_plan')).toBeInTheDocument()
    expect(screen.getByTestId('plan-type-icon-local_plan')).toBeInTheDocument()

    // Expand the Task plan row and verify markdown body renders
    const planCards = screen.getAllByTestId('plan-card')
    const taskPlanCard = planCards.find((c) => c.textContent?.includes('Fix login redirect loop'))!
    const localPlanCard = planCards.find((c) => c.textContent?.includes('Unified Plans View Rollout'))!

    fireEvent.click(taskPlanCard.querySelector('[data-testid="plan-card-header"]')!)
    expect(screen.getByText('Inspect auth middleware')).toBeInTheDocument()

    // Local plan overflow menu has Track as Spec; clicking posts to /specs/from-plan
    openPlanOverflow(localPlanCard)
    const trackBtn = screen.getByTestId('track-plan-as-spec-button') as HTMLButtonElement
    expect(trackBtn).not.toBeNull()
    expect(trackBtn.textContent).toContain('Track as Spec')
    fireEvent.click(trackBtn)

    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith('/specs/from-plan', {
        plan_path: '/workspace/repo/plans/2026-04-12-plans-view.md',
        title: 'Unified Plans View Rollout',
      })
    })

    // Clicking the plan title navigates directly to /chat?file=<encoded path>
    const titleBtn = taskPlanCard.querySelector('[data-testid="plan-title-button"]') as HTMLButtonElement
    expect(titleBtn).not.toBeNull()
    fireEvent.click(titleBtn)

    await waitFor(() => {
      expect(screen.getByTestId('chat-route-probe')).toHaveTextContent(
        `/chat?file=${encodeURIComponent('transcripts/plan-fix-login.md')}`
      )
    })
  })
})

describe('Plans page redesign', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
  })

  it('opens with the last plan list at once, without waiting for the computer', async () => {
    const plan = { path: '/p/launch.md', filename: 'launch.md', title: 'Launch plan', plan_type: 'saved_plan', body: '# Launch plan\n\nShip it.', updated_at: new Date().toISOString() }
    mockedApiGet.mockImplementation((path: string) =>
      Promise.resolve(path.startsWith('/specs/plans') ? { plans: [plan], task_plans: [] } : { docs: [] }) as never)
    act(() => useAppStore.setState({ activeRepoPath: '/code/one' }))
    const first = render(<MemoryRouter><Specs /></MemoryRouter>)
    expect(await screen.findByText('Launch plan')).toBeInTheDocument()
    first.unmount()

    mockedApiGet.mockImplementation(() => new Promise(() => {}) as never)
    render(<MemoryRouter><Specs /></MemoryRouter>)
    expect(screen.getByText('Launch plan')).toBeInTheDocument()
    expect(screen.queryByTestId('plans-loading-skeleton')).not.toBeInTheDocument()
    // The full text is left out, because hundreds of plans would not fit.
    expect(window.localStorage.getItem('myos.planListCache.v1')).not.toContain('"body"')
    window.localStorage.clear()
    act(() => useAppStore.setState({ activeRepoPath: null }))
  })

  it('neither saves nor shows a saved list while the project is not known', async () => {
    window.localStorage.setItem('myos.planListCache.v1', JSON.stringify([{ path: '/p/x.md', filename: 'x.md', title: 'Whose plan is this', plan_type: 'saved_plan' }]))
    act(() => useAppStore.setState({ activeRepoPath: null, hydrated: false }))
    mockedApiGet.mockImplementation(((path: string) => Promise.resolve(path.startsWith('/specs/plans')
      ? { plans: [{ path: '/p/new.md', filename: 'new.md', title: 'New plan', plan_type: 'saved_plan' }], task_plans: [] } : { docs: [] })) as never)
    const view = render(<MemoryRouter><Specs /></MemoryRouter>)
    expect(screen.queryByText('Whose plan is this')).not.toBeInTheDocument()
    expect(await screen.findByText('New plan')).toBeInTheDocument()
    expect(window.localStorage.getItem('myos.planListCache.v1')).toContain('Whose plan')
    view.unmount()
    // A list saved by an older version has no note of whose it is.
    act(() => useAppStore.setState({ activeRepoPath: '/code/two' }))
    mockedApiGet.mockImplementation((() => new Promise(() => {})) as never)
    render(<MemoryRouter><Specs /></MemoryRouter>)
    expect(screen.queryByText('Whose plan is this')).not.toBeInTheDocument()
    act(() => useAppStore.setState({ activeRepoPath: null }))
    window.localStorage.clear()
  })

  it.each([
    ['another project opens', () => useAppStore.setState({ activeRepoPath: '/code/two' })],
    ['Demo Mode turns on', () => enterDemoMode()],
    ['another computer is chosen', () => { window.dispatchEvent(new Event('youros-session-switch')) }],
  ])('a delete that can still be undone stays behind when %s', async (_what, change) => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    vi.mocked(api.delete).mockClear()
    mockedApiGet.mockImplementation(((path: string) => Promise.resolve(path === '/specs'
      ? { docs: [{ path: 'docs/spec/private.md', filename: 'private.md', title: 'Private plan', status: 'draft', task_ids: [], acceptance_criteria: [] }] }
      : { plans: [], task_plans: [] })) as never)
    act(() => useAppStore.setState({ activeRepoPath: '/code/one' }))
    try {
      const view = render(<MemoryRouter><Specs /></MemoryRouter>)
      await screen.findByText('Private plan')
      openSpecOverflow(screen.getByTestId('spec-card'))
      fireEvent.click(screen.getByTestId('delete-spec-button'))
      expect(screen.getByTestId('undo-delete-spec-toast')).toBeInTheDocument()
      mockedApiGet.mockImplementation((() => new Promise(() => {})) as never)
      act(change)
      expect(screen.queryByTestId('undo-delete-spec-toast')).not.toBeInTheDocument()
      expect(screen.queryByText('Private plan')).not.toBeInTheDocument()
      await act(async () => { vi.advanceTimersByTime(6000) })
      // The same path could be someone else's plan by now.
      expect(api.delete).not.toHaveBeenCalled()
      view.unmount()
    } finally {
      vi.useRealTimers()
      act(() => { exitDemoMode(); useAppStore.setState({ activeRepoPath: null }) })
    }
  })

  it.each([
    ['another project opens', () => useAppStore.setState({ activeRepoPath: '/code/two' })],
    ['Demo Mode turns on', () => enterDemoMode()],
    ['another computer is chosen', () => { window.dispatchEvent(new Event('youros-session-switch')) }],
  ])('never mixes plans when %s, also from a late answer', async (_what, change) => {
    const answer = (title: string) => ({ docs: [], task_plans: [], plans: [{ path: `/p/${title}.md`, filename: `${title}.md`, title, plan_type: 'saved_plan', updated_at: new Date().toISOString() }] })
    const waiting: ((v: unknown) => void)[] = []
    let hold = false
    let title = 'Private plan'
    mockedApiGet.mockImplementation(((path: string) => {
      if (!path.startsWith('/specs/plans')) return Promise.resolve({ docs: [] })
      return hold ? new Promise((resolve) => waiting.push(resolve)) : Promise.resolve(answer(title))
    }) as never)
    act(() => useAppStore.setState({ activeRepoPath: '/code/one' }))
    try {
      const view = render(<MemoryRouter><Specs /></MemoryRouter>)
      expect(await screen.findByText('Private plan')).toBeInTheDocument()
      hold = true
      act(() => bumpSpecs())
      hold = false
      title = 'New place plan'
      act(change)
      expect(screen.queryByText('Private plan')).not.toBeInTheDocument()
      await act(async () => waiting.forEach((resolve) => resolve(answer('Private late plan'))))
      expect(await screen.findByText('New place plan')).toBeInTheDocument()
      expect(screen.queryByText('Private late plan')).not.toBeInTheDocument()
      view.unmount()
    } finally {
      act(() => { exitDemoMode(); useAppStore.setState({ activeRepoPath: null }) })
    }
  })

  it('shows a loading skeleton instead of flashing "No specs yet" while plans are loading', async () => {
    let resolveSpecs!: (val: unknown) => void
    let resolvePlans!: (val: unknown) => void
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') return new Promise((r) => { resolveSpecs = r })
      if (path === '/specs/plans?include_all=true') return new Promise((r) => { resolvePlans = r })
      if (path === '/specs/templates') return Promise.resolve({ templates: [] })
      return Promise.resolve({})
    })

    renderSpecs()

    // While both requests are pending, skeleton is visible and empty state never flashes
    expect(screen.getByTestId('plans-loading-skeleton')).toBeInTheDocument()
    expect(screen.queryByText('No specs yet')).not.toBeInTheDocument()

    // Even if /specs resolves empty while /specs/plans is still loading, still no flash
    resolveSpecs({ docs: [] })
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalledWith('/specs'))
    expect(screen.getByTestId('plans-loading-skeleton')).toBeInTheDocument()
    expect(screen.queryByText('No specs yet')).not.toBeInTheDocument()

    // Once /specs/plans resolves empty too, empty state appears
    resolvePlans({ plans: [], task_plans: [] })
    await waitFor(() => expect(screen.getByText('No specs yet')).toBeInTheDocument())
    expect(screen.queryByTestId('plans-loading-skeleton')).not.toBeInTheDocument()
  })

  it('scopes status filter pills and Completed specs toggle strictly to the Specs tab', async () => {
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') return Promise.resolve(mockDocsResponse)
      if (path === '/specs/plans?include_all=true') {
        return Promise.resolve({
          plans: [
            {
              filename: '2026-04-12-local.md',
              path: '/workspace/plans/2026-04-12-local.md',
              title: 'Local Plan Alpha',
              modified_at: '2026-04-12T10:00:00Z',
              plan_type: 'local_plan',
            },
          ],
          task_plans: [],
        })
      }
      if (path === '/specs/templates') return Promise.resolve({ templates: [] })
      return Promise.resolve({})
    })

    renderSpecs()
    await waitFor(() => expect(screen.getByText('Local Plan Alpha')).toBeInTheDocument())

    // Hidden on All tab
    expect(screen.queryByTestId('stage-filter-draft')).not.toBeInTheDocument()
    expect(screen.queryByTestId('stage-filter-ready')).not.toBeInTheDocument()
    expect(screen.queryByTestId('stage-filter-in_progress')).not.toBeInTheDocument()
    expect(screen.queryByTestId('show-history-button')).not.toBeInTheDocument()

    // Visible on Specs tab
    switchToSpecsTab()
    expect(screen.getByTestId('stage-filter-draft')).toBeInTheDocument()
    expect(screen.getByTestId('stage-filter-ready')).toBeInTheDocument()
    expect(screen.getByTestId('stage-filter-in_progress')).toBeInTheDocument()
    expect(screen.getByTestId('show-history-button')).toHaveTextContent('Completed specs')

    // Hidden on Task plans and Local plans tabs
    fireEvent.click(screen.getByTestId('plan-type-filter-task_plans'))
    expect(screen.queryByTestId('stage-filter-draft')).not.toBeInTheDocument()
    fireEvent.click(screen.getByTestId('plan-type-filter-local_plans'))
    expect(screen.queryByTestId('stage-filter-draft')).not.toBeInTheDocument()
  })

  it('supports searching plans, sorting (Last updated, Created, A to Z), and date grouping', async () => {
    const now = new Date()
    const todayIso = new Date(now.getFullYear(), now.getMonth(), now.getDate(), 12, 0, 0).toISOString()
    const yesterdayIso = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1, 12, 0, 0).toISOString()
    const olderIso = '2025-01-10T12:00:00Z'

    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') {
        return Promise.resolve({
          docs: [
            {
              path: 'docs/draft/zebra.md',
              filename: 'zebra.md',
              title: 'Zebra Migration',
              status: 'draft',
              created_at: todayIso,
              promoted_at: '',
              body: '> **Goal:** Clean up `app/src/pages/Specs.tsx` and `/Users/dev/notes.md` quickly.',
            },
          ],
        })
      }
      if (path === '/specs/plans?include_all=true') {
        return Promise.resolve({
          plans: [
            {
              filename: 'alpha.md',
              path: '/workspace/plans/alpha.md',
              title: 'Alpha Rollout',
              created_at: olderIso,
              modified_at: yesterdayIso,
              plan_type: 'local_plan',
              body: '## Summary\nShip the alpha build.',
            },
            {
              filename: 'middle.md',
              path: '/workspace/plans/middle.md',
              title: 'Middle Cleanup',
              created_at: olderIso,
              modified_at: olderIso,
              plan_type: 'local_plan',
              body: 'Archive stale scripts.',
            },
          ],
          task_plans: [],
          total_plans: 18,
        })
      }
      if (path === '/specs/templates') return Promise.resolve({ templates: [] })
      return Promise.resolve({})
    })

    renderSpecs()
    await waitFor(() => expect(screen.getByText('Zebra Migration')).toBeInTheDocument())

    // Real total counts in tabs use total_plans when provided
    expect(screen.getByTestId('plan-type-filter-local_plans')).toHaveTextContent('18')
    expect(screen.getByTestId('plan-type-filter-specs')).toHaveTextContent('1')
    expect(screen.getByTestId('plan-type-filter-all')).toHaveTextContent('19')

    // Date groups render non-empty buckets (Today, Yesterday, Earlier) and omit empty This week
    expect(screen.getByTestId('plan-date-group-today')).toBeInTheDocument()
    expect(screen.getByTestId('plan-date-group-yesterday')).toBeInTheDocument()
    expect(screen.queryByTestId('plan-date-group-this_week')).not.toBeInTheDocument()
    expect(screen.getByTestId('plan-date-group-earlier')).toBeInTheDocument()

    // Preview strips markdown markers and file paths
    expect(screen.getByText('Goal: Clean up and quickly.')).toBeInTheDocument()

    // Switching sort to A to Z renders a flat list without date headings in alphabetical order
    fireEvent.change(screen.getByTestId('plans-sort-select'), { target: { value: 'alpha' } })
    expect(screen.getByTestId('plans-flat-list')).toBeInTheDocument()
    expect(screen.queryByTestId('plan-date-group-today')).not.toBeInTheDocument()

    const flatText = screen.getByTestId('plans-flat-list').textContent || ''
    expect(flatText.indexOf('Alpha Rollout')).toBeLessThan(flatText.indexOf('Middle Cleanup'))
    expect(flatText.indexOf('Middle Cleanup')).toBeLessThan(flatText.indexOf('Zebra Migration'))

    // Search filters across all visible plan types
    const searchInput = screen.getByTestId('plans-search-input')
    fireEvent.change(searchInput, { target: { value: 'Alpha' } })
    expect(screen.getByText('Alpha Rollout')).toBeInTheDocument()
    expect(screen.queryByText('Zebra Migration')).not.toBeInTheDocument()
    expect(screen.queryByText('Middle Cleanup')).not.toBeInTheDocument()

    // Zero matches shows search empty state
    fireEvent.change(searchInput, { target: { value: 'no-such-plan-xyz' } })
    expect(screen.getByText('No matching plans')).toBeInTheDocument()
  })

  it('combines Import from plan and Import spec file into one Import dropdown menu', async () => {
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') return Promise.resolve({ docs: [] })
      if (path === '/specs/plans?include_all=true') return Promise.resolve({ plans: [], task_plans: [] })
      if (path === '/specs/templates') return Promise.resolve({ templates: [] })
      return Promise.resolve({})
    })

    renderSpecs()
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalledWith('/specs'))

    expect(screen.queryByTestId('import-menu')).not.toBeInTheDocument()
    fireEvent.click(screen.getByTestId('import-menu-button'))
    expect(screen.getByTestId('import-menu')).toBeInTheDocument()
    expect(screen.getByTestId('import-from-plan-button')).toBeInTheDocument()
    expect(screen.getByTestId('import-spec-button')).toBeInTheDocument()
  })

  it('cleanPreviewSnippet strips raw markdown and file paths cleanly', () => {
    expect(
      cleanPreviewSnippet('> **Heads up:** Check `app/src/pages/Specs.tsx:42` and [docs](https://example.com).')
    ).toBe('Heads up: Check and docs.')
    expect(cleanPreviewSnippet('### Simple Heading')).toBe('Simple Heading')
  })
})

describe('Wave 2H: Unified delivery card, Build revision safety, Workflows, and Run Until Done limits', () => {
  const mockedApiPatch = vi.mocked(api.patch)

  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText: vi.fn().mockResolvedValue(undefined) },
    })
  })

  it('retires competing page banners on promoted specs while keeping 44px action buttons and showing stale next_step on completed specs whose requirements changed', async () => {
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') {
        return Promise.resolve({
          docs: [
            {
              path: 'docs/spec/ready-promoted.md',
              filename: 'ready-promoted.md',
              title: 'Ready Promoted Plan',
              spec_id: 'S101',
              spec_revision: 2,
              status: 'ready',
              created_at: '2026-12-31T08:00:00Z',
              promoted_at: '2026-12-31T08:05:00Z',
              body: '- [ ] First check',
              acceptance_criteria: [{ text: 'First check', checked: false }],
            },
            {
              path: 'docs/spec/changed-complete.md',
              filename: 'changed-complete.md',
              title: 'Completed But Changed Plan',
              spec_id: 'S102',
              spec_revision: 5,
              status: 'complete',
              created_at: '2026-12-31T07:00:00Z',
              promoted_at: '2026-12-31T07:05:00Z',
              body: '- [x] First check',
              acceptance_criteria: [{ text: 'First check', checked: true }],
            },
          ],
        })
      }
      if (path === '/specs/by-id/S101/receipts') {
        return Promise.resolve({
          spec_id: 'S101',
          spec_revision: 2,
          delivery_state: 'unstarted',
          receipts: [],
          next_step: {
            row: 9,
            kind: 'unchecked_criteria',
            status_label: 'Ready',
            summary: 'Open the first unchecked item, or start building.',
            actions: ['resume_work', 'view_evidence'],
          },
        })
      }
      if (path === '/specs/by-id/S102/receipts') {
        return Promise.resolve({
          spec_id: 'S102',
          spec_revision: 5,
          delivery_state: 'stale',
          receipts: [],
          next_step: {
            row: 8,
            kind: 'stale_proof',
            status_label: 'Needs recheck',
            summary: 'The plan changed after its proof was collected. Check the affected parts again.',
            actions: ['resume_work', 'view_evidence'],
            stale_items: ['ac_1: First check'],
          },
        })
      }
      if (path === '/specs/templates') return Promise.resolve({ templates: [] })
      if (path.includes('/tasks')) return Promise.resolve({ tasks: [] })
      return Promise.resolve({ repos: [] })
    })

    renderSpecs()
    const readyCard = await screen.findByText('Ready Promoted Plan')
    fireEvent.click(readyCard.closest('[data-testid="spec-card"]')!)

    expect(await screen.findByTestId('spec-next-step-card')).toHaveTextContent(
      'Next: Open the first unchecked item, or start building.'
    )
    // Old competing page banner outside SpecDeliveryPanel is retired
    expect(
      screen.queryByText(/Click "Build it" to turn this spec into tasks and spawn a builder agent/i)
    ).not.toBeInTheDocument()

    const buildBtn = screen.getByTestId('build-button')
    expect(buildBtn.className).toContain('min-h-[44px]')

    // Completed plan with stale requirements shows row 8 next_step, not "Every task closed and the feature is live"
    switchToSpecsTab()
    fireEvent.click(screen.getByTestId('show-history-button'))
    const doneCard = await screen.findByText('Completed But Changed Plan')
    fireEvent.click(doneCard.closest('[data-testid="spec-card"]')!)

    expect(await screen.findByTestId('spec-next-step-card')).toHaveTextContent(
      'Check the affected parts again.'
    )
    expect(screen.queryByTestId('spec-fully-done')).not.toBeInTheDocument()
  })

  it('sends expected_revision and reusable request_id on Build, refreshes on 409 stale plan, and names actual working AI on provider mismatch', async () => {
    let specsFetchCount = 0
    let buildSucceeded = false
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') {
        specsFetchCount += 1
        return Promise.resolve({
          docs: [
            {
              path: 'docs/spec/rev-plan.md',
              filename: 'rev-plan.md',
              title: 'Revision Guarded Plan',
              spec_id: 'S200',
              spec_revision: specsFetchCount === 1 ? 3 : 4,
              status: buildSucceeded ? 'in-progress' : 'ready',
              created_at: '2026-12-31T09:00:00Z',
              promoted_at: '2026-12-31T09:05:00Z',
              body: '- [ ] Guard build revision',
              acceptance_criteria: [{ text: 'Guard build revision', checked: false }],
            },
          ],
        })
      }
      if (path.includes('spawn-preflight')) return Promise.resolve({ conflicts: [] })
      if (path === '/specs/templates') return Promise.resolve({ templates: [] })
      if (path.includes('/tasks')) return Promise.resolve({ tasks: [] })
      return Promise.resolve({ repos: [] })
    })

    // Attempt 1: transient network failure -> retry must reuse exact same request_id
    mockedApiPost.mockRejectedValueOnce(new TypeError('Network connection lost'))
    // Attempt 2: 409 stale plan -> refreshes plan and shows plain-English message
    mockedApiPost.mockRejectedValueOnce(
      new ApiError(409, JSON.stringify({ detail: { error: 'stale_plan', current_revision: 4 } }))
    )
    // Attempt 3: succeeds on rev 4 with provider mismatch (requested Gemini, actual Claude)
    mockedApiPost.mockImplementationOnce(async () => {
      buildSucceeded = true
      return {
        agents: ['builder-claude-9'],
        message: 'Started 1 agent on Claude.',
        requested_provider: 'gemini',
        actual_provider: 'claude',
        provider_switch_reason: 'Gemini CLI is not signed in',
      }
    })

    renderSpecs()
    const card = await screen.findByText('Revision Guarded Plan')
    fireEvent.click(card.closest('[data-testid="spec-card"]')!)

    const buildBtn = await screen.findByTestId('build-button')
    fireEvent.click(buildBtn)

    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledTimes(1)
    })
    const firstBody = mockedApiPost.mock.calls[0][1] as { expected_revision: number; request_id: string }
    expect(firstBody.expected_revision).toBe(3)
    expect(typeof firstBody.request_id).toBe('string')
    expect(firstBody.request_id.length).toBeGreaterThan(6)

    // Retry after lost connection reuses the exact same request_id
    await waitFor(() => expect(screen.getByTestId('build-button')).not.toBeDisabled())
    fireEvent.click(screen.getByTestId('build-button'))

    await waitFor(() => {
      expect(
        screen.getByText('This plan changed since you opened it. Showing the latest version.')
      ).toBeInTheDocument()
    })
    const secondBody = mockedApiPost.mock.calls[1][1] as { expected_revision: number; request_id: string }
    expect(secondBody.request_id).toBe(firstBody.request_id)
    expect(specsFetchCount).toBeGreaterThanOrEqual(2)

    // Next press after 409 sends updated expected_revision=4 with a fresh request_id and shows AI mismatch
    fireEvent.click(screen.getByTestId('build-button'))
    await waitFor(() => {
      expect(screen.getByTestId('build-provider-mismatch')).toBeInTheDocument()
    })
    const thirdBody = mockedApiPost.mock.calls[2][1] as { expected_revision: number; request_id: string }
    expect(thirdBody.expected_revision).toBe(4)
    expect(thirdBody.request_id).not.toBe(firstBody.request_id)
    expect(screen.getByTestId('build-provider-mismatch')).toHaveTextContent(/Claude/)
    expect(screen.getByTestId('build-provider-mismatch')).toHaveTextContent(/Gemini/)
  })

  it('suggests Feature development on a new engineering plan without starting anything, and renders Workflow row with Change, Duplicate, Edit, Remove, Save for reuse, and stage preview with Cost unknown', async () => {
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') {
        return Promise.resolve({
          docs: [
            {
              path: 'docs/spec/new-eng.md',
              filename: 'new-eng.md',
              title: 'New Engineering Feature',
              spec_id: 'S301',
              spec_revision: 1,
              type: 'engineering',
              status: 'ready',
              created_at: '2026-12-31T10:00:00Z',
              promoted_at: '2026-12-31T10:05:00Z',
              body: '- [ ] Ship isolated worktree stages',
              acceptance_criteria: [{ text: 'Ship isolated worktree stages', checked: false }],
              allowed_files: ['app/src/pages/Specs.tsx'],
            },
          ],
        })
      }
      if (path === '/workflows/plan-templates') {
        return Promise.resolve({
          workflows: [
            {
              id: 'feature_development',
              name: 'Feature development',
              stages: [
                { id: 'research', name: 'Research', role: 'research', provider: 'gemini', files: [], reviewer: 'None', approvals: [] },
                { id: 'plan', name: 'Plan', role: 'plan', provider: 'claude', files: [], reviewer: 'Human', approvals: ['Approve scope'] },
                { id: 'implement', name: 'Implement', role: 'implement', provider: 'claude', files: ['app/src/pages/Specs.tsx'], reviewer: 'Codex', approvals: [] },
                { id: 'verify', name: 'Verify', role: 'verify', provider: 'claude', files: ['app/src/pages/Specs.tsx'], reviewer: 'None', approvals: [] },
                { id: 'review', name: 'Review', role: 'review', provider: 'codex', files: ['app/src/pages/Specs.tsx'], reviewer: 'Codex', approvals: ['Final acceptance'] },
              ],
            },
            {
              id: 'quick_change',
              name: 'Quick change',
              stages: [
                { id: 'implement', name: 'Implement', role: 'implement', provider: 'claude', files: ['app/src/pages/Specs.tsx'], reviewer: 'Codex', approvals: [] },
                { id: 'test', name: 'Test', role: 'verify', provider: 'claude', files: ['app/src/pages/Specs.tsx'], reviewer: 'None', approvals: [] },
                { id: 'review', name: 'Review', role: 'review', provider: 'codex', files: ['app/src/pages/Specs.tsx'], reviewer: 'Codex', approvals: ['Final acceptance'] },
              ],
            },
          ],
        })
      }
      if (path.includes('spawn-preflight')) return Promise.resolve({ conflicts: [] })
      if (path === '/specs/templates') return Promise.resolve({ templates: [] })
      if (path.includes('/tasks')) return Promise.resolve({ tasks: [] })
      return Promise.resolve({ repos: [] })
    })
    mockedApiPatch.mockResolvedValue({ ok: true })
    mockedApiPost.mockImplementation((url: string) => {
      if (url.includes('/build?preview=true')) {
        return Promise.resolve({
          preview: true,
          stage: {
            id: 'research',
            name: 'Research',
            index: 1,
            total: 5,
            provider: 'gemini',
            files: ['app/src/pages/Specs.tsx'],
            approvals: ['Stops after this stage and waits for your approval'],
            estimated_cost: null,
          },
        })
      }
      if (url === '/workflows/plan-templates') {
        return Promise.resolve({ ok: true, id: 'saved_clean_workflow' })
      }
      return Promise.resolve({ agents: ['stage-research-1'], message: 'Started Research stage.' })
    })

    renderSpecs()
    const card = await screen.findByText('New Engineering Feature')
    fireEvent.click(card.closest('[data-testid="spec-card"]')!)

    // Suggests Feature development and starts nothing automatically
    const suggestion = await screen.findByTestId('workflow-suggestion')
    expect(suggestion).toHaveTextContent('Feature development')
    expect(mockedApiPost).not.toHaveBeenCalled()

    // Accept the suggestion -> renders collapsed Workflow row with name and stage count
    fireEvent.click(screen.getByTestId('accept-suggested-workflow-button'))
    await waitFor(() => {
      expect(mockedApiPatch).toHaveBeenCalledWith(
        '/specs/by-id/S301/workflow',
        expect.objectContaining({ workflow_id: 'feature_development' })
      )
    })

    const workflowRow = await screen.findByTestId('plan-workflow-row')
    expect(workflowRow).toHaveTextContent('Feature development')
    expect(workflowRow).toHaveTextContent('5 stages')
    expect(screen.queryByTestId('plan-workflow-details')).not.toBeInTheDocument()

    // Expand workflow row -> shows stages, files, per-step AI, reviewer, approvals, and 44px controls
    fireEvent.click(screen.getByTestId('plan-workflow-toggle'))
    const details = await screen.findByTestId('plan-workflow-details')
    expect(details).toHaveTextContent('Implement')
    expect(details).toHaveTextContent('app/src/pages/Specs.tsx')
    expect(details).toHaveTextContent('Codex')
    expect(details).toHaveTextContent('Final acceptance')

    for (const testId of [
      'workflow-change-button',
      'workflow-duplicate-button',
      'workflow-edit-button',
      'workflow-remove-button',
      'workflow-save-reuse-button',
    ]) {
      const btn = screen.getByTestId(testId)
      expect(btn.className).toContain('min-h-[44px]')
    }

    // Save workflow for reuse: flags private paths / keys in custom instructions and strips project paths
    fireEvent.click(screen.getByTestId('workflow-save-reuse-button'))
    const reuseModal = await screen.findByTestId('save-workflow-reuse-modal')
    expect(reuseModal).toBeInTheDocument()
    fireEvent.change(screen.getByTestId('workflow-reuse-instructions-input'), {
      target: { value: 'Check /Users/alex/secret-folder with sk-live-12345' },
    })
    expect(screen.getByTestId('workflow-reuse-flagged-warning')).toBeInTheDocument()
    expect(screen.getByTestId('confirm-save-workflow-reuse-button')).toBeDisabled()
    fireEvent.change(screen.getByTestId('workflow-reuse-instructions-input'), {
      target: { value: 'Run unit tests before independent review.' },
    })
    fireEvent.click(screen.getByTestId('confirm-save-workflow-reuse-button'))
    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith(
        '/workflows/plan-templates',
        expect.not.objectContaining({ repo_path: expect.anything(), project_id: expect.anything() })
      )
    })

    // Pressing Build previews the next stage first with Cost unknown before starting 1 stage
    fireEvent.click(screen.getByTestId('build-button'))
    const previewModal = await screen.findByTestId('workflow-stage-preview-modal')
    expect(previewModal).toHaveTextContent('Research')
    expect(screen.getByTestId('stage-preview-cost')).toHaveTextContent(/Cost unknown/i)

    fireEvent.click(screen.getByTestId('confirm-start-stage-button'))
    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith(
        `/specs/${encodeURIComponent('docs/spec/new-eng.md')}/build`,
        expect.objectContaining({
          stage_id: 'research',
          run_mode: 'one_stage_at_a_time',
          expected_revision: 1,
        })
      )
    })
  })

  it('requires explicit agreement to the Before you start summary for Run Until Done and asks again if a limit changes', async () => {
    const initialServerDigest = '1'.repeat(64)
    const updatedServerDigest = '2'.repeat(64)
    let resolveUpdatedPreview: ((value: unknown) => void) | null = null

    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') {
        return Promise.resolve({
          docs: [
            {
              path: 'docs/spec/unattended.md',
              filename: 'unattended.md',
              title: 'Unattended Feature Run',
              spec_id: 'S302',
              spec_revision: 2,
              workflow_id: 'quick_change',
              workflow_run_mode: 'until_done',
              status: 'ready',
              created_at: '2026-12-31T11:00:00Z',
              promoted_at: '2026-12-31T11:05:00Z',
              body: '- [ ] Finish unattended run safely',
              acceptance_criteria: [{ text: 'Finish unattended run safely', checked: false }],
            },
          ],
        })
      }
      if (path.includes('spawn-preflight')) return Promise.resolve({ conflicts: [] })
      if (path === '/specs/templates') return Promise.resolve({ templates: [] })
      if (path.includes('/tasks')) return Promise.resolve({ tasks: [] })
      return Promise.resolve({ repos: [] })
    })
    mockedApiPost.mockImplementation((path: string, body?: Record<string, unknown>) => {
      if (path === `/specs/${encodeURIComponent('docs/spec/unattended.md')}/build?preview=true`) {
        const limits = (body?.limits ?? {}) as Record<string, unknown>
        if (limits.max_agent_starts === 12) {
          return new Promise((resolve) => {
            resolveUpdatedPreview = resolve
          })
        }
        return Promise.resolve({
          preview: true,
          workflow_id: 'quick_change',
          run_mode: 'until_done',
          limits_summary: {
            summary_digest: initialServerDigest,
            max_starts: 10,
            max_repair_rounds_per_finding: 2,
            max_active_minutes: 60,
            billing_mode: 'subscription',
            max_spend_usd: 0,
          },
        })
      }
      return Promise.resolve({ agents: ['unattended-1'], message: 'Run started.' })
    })

    renderSpecs()
    const card = await screen.findByText('Unattended Feature Run')
    fireEvent.click(card.closest('[data-testid="spec-card"]')!)

    fireEvent.click(await screen.findByTestId('build-button'))

    const modal = await screen.findByTestId('run-until-done-summary-modal')
    expect(modal).toHaveTextContent('Before you start')
    expect(modal).toHaveTextContent('10')
    expect(modal).toHaveTextContent('60 minutes')
    expect(modal).toHaveTextContent('Your subscription')
    expect(modal).toHaveTextContent('$0')
    expect(modal).toHaveTextContent('Never merge, deploy, or publish')
    expect(modal).toHaveTextContent('One never counts as another')

    // Preview was fetched from the server, and no real build has started yet
    expect(mockedApiPost).toHaveBeenCalledWith(
      `/specs/${encodeURIComponent('docs/spec/unattended.md')}/build?preview=true`,
      expect.objectContaining({
        preview: true,
        workflow_id: 'quick_change',
        run_mode: 'until_done',
        expected_revision: 2,
        limits: expect.objectContaining({
          max_agent_starts: 10,
          max_repair_rounds: 2,
          max_minutes: 60,
          billing_mode: 'subscription',
          allow_paid_key: false,
          max_spend_usd: 0,
        }),
      })
    )
    expect(
      mockedApiPost.mock.calls.some(
        ([calledPath]) =>
          calledPath === `/specs/${encodeURIComponent('docs/spec/unattended.md')}/build`
      )
    ).toBe(false)

    const startBtn = screen.getByTestId('confirm-run-until-done-button')
    expect(startBtn).toBeDisabled()

    // Agree first using initial server digest
    fireEvent.click(screen.getByTestId('agree-limits-checkbox'))
    expect(startBtn).not.toBeDisabled()

    // Changing a limit after agreeing clears agreement, triggers a server preview refresh, and disables start until refreshed
    fireEvent.change(screen.getByTestId('limit-max-starts-input'), {
      target: { value: '12' },
    })
    expect(screen.getByTestId('limits-changed-notice')).toBeInTheDocument()
    expect(startBtn).toBeDisabled()

    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith(
        `/specs/${encodeURIComponent('docs/spec/unattended.md')}/build?preview=true`,
        expect.objectContaining({
          preview: true,
          workflow_id: 'quick_change',
          run_mode: 'until_done',
          limits: expect.objectContaining({
            max_agent_starts: 12,
          }),
        })
      )
    })

    // While the refreshed server digest is still loading, start stays disabled
    expect(startBtn).toBeDisabled()
    expect(screen.getByTestId('agree-limits-checkbox')).toBeDisabled()

    // Deliver the refreshed server summary digest
    expect(resolveUpdatedPreview).not.toBeNull()
    resolveUpdatedPreview!({
      preview: true,
      workflow_id: 'quick_change',
      run_mode: 'until_done',
      limits_summary: {
        summary_digest: updatedServerDigest,
        max_starts: 12,
        max_repair_rounds_per_finding: 2,
        max_active_minutes: 60,
        billing_mode: 'subscription',
        max_spend_usd: 0,
      },
    })

    // Re-agree to updated server summary and start
    await waitFor(() => {
      expect(screen.getByTestId('agree-limits-checkbox')).not.toBeDisabled()
    })
    fireEvent.click(screen.getByTestId('agree-limits-checkbox'))
    expect(startBtn).not.toBeDisabled()
    fireEvent.click(startBtn)

    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith(
        `/specs/${encodeURIComponent('docs/spec/unattended.md')}/build`,
        expect.objectContaining({
          run_mode: 'until_done',
          expected_revision: 2,
          agreed_summary_digest: updatedServerDigest,
          limits: expect.objectContaining({
            max_agent_starts: 12,
            max_repair_rounds: 2,
            max_minutes: 60,
            billing_mode: 'subscription',
            allow_paid_key: false,
            max_spend_usd: 0,
          }),
        })
      )
    })

    const startBuildCall = mockedApiPost.mock.calls.find(
      ([calledPath]) =>
        calledPath === `/specs/${encodeURIComponent('docs/spec/unattended.md')}/build`
    )
    const sentDigest = (startBuildCall?.[1] as Record<string, unknown> | undefined)
      ?.agreed_summary_digest
    expect(sentDigest).toBe(updatedServerDigest)
    expect(String(sentDigest)).not.toMatch(/^limits-/)
  })

  it('supports Duplicate, per-step AI Edit, Change, and Remove on Workflow row, and hides mutation buttons on view/interact phones', async () => {
    let phonePermission: string | null = null
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') {
        return Promise.resolve({
          docs: [
            {
              path: 'docs/spec/wf-edit.md',
              filename: 'wf-edit.md',
              title: 'Workflow Edit Spec',
              spec_id: 'S310',
              spec_revision: 1,
              workflow_id: 'quick_change',
              status: 'ready',
              created_at: '2026-12-31T11:30:00Z',
              promoted_at: '2026-12-31T11:35:00Z',
              body: '- [ ] Edit workflow stages cleanly',
              acceptance_criteria: [{ text: 'Edit workflow stages cleanly', checked: false }],
            },
          ],
        })
      }
      if (path === '/remote-access/session') {
        return Promise.resolve(
          phonePermission
            ? { is_remote: true, authenticated: true, permission: phonePermission, platform_label: 'Mac' }
            : {}
        )
      }
      if (path === '/specs/templates') return Promise.resolve({ templates: [] })
      if (path.includes('/tasks')) return Promise.resolve({ tasks: [] })
      return Promise.resolve({ repos: [] })
    })
    mockedApiPatch.mockResolvedValue({ ok: true })

    const { unmount } = renderSpecs()
    const card = await screen.findByText('Workflow Edit Spec')
    fireEvent.click(card.closest('[data-testid="spec-card"]')!)

    const row = await screen.findByTestId('plan-workflow-row')
    expect(row).toHaveTextContent('Quick change')
    expect(row).toHaveTextContent('3 stages')

    fireEvent.click(screen.getByTestId('plan-workflow-toggle'))
    await screen.findByTestId('plan-workflow-details')

    // Duplicate makes an independent copy
    fireEvent.click(screen.getByTestId('workflow-duplicate-button'))
    await waitFor(() => {
      expect(screen.getByTestId('plan-workflow-row')).toHaveTextContent('Quick change (Copy)')
    })

    // Edit per-step AI choice
    fireEvent.click(screen.getByTestId('workflow-edit-button'))
    expect(screen.getByTestId('workflow-inline-editor')).toBeInTheDocument()
    fireEvent.change(screen.getByTestId('workflow-stage-ai-implement'), {
      target: { value: 'codex' },
    })
    await waitFor(() => {
      expect(mockedApiPatch).toHaveBeenCalledWith(
        '/specs/by-id/S310/workflow',
        expect.objectContaining({
          workflow: expect.objectContaining({
            stages: expect.arrayContaining([
              expect.objectContaining({ id: 'implement', provider: 'codex' }),
            ]),
          }),
        })
      )
    })

    // Remove clears the workflow from the plan
    fireEvent.click(screen.getByTestId('workflow-remove-button'))
    await waitFor(() => {
      expect(screen.queryByTestId('plan-workflow-row')).not.toBeInTheDocument()
    })

    unmount()

    // On an interact phone, mutating buttons (Build it, Unlock and edit, Workflow mutators) are hidden
    phonePermission = 'interact'
    renderSpecs()
    const phoneCard = await screen.findByText('Workflow Edit Spec')
    fireEvent.click(phoneCard.closest('[data-testid="spec-card"]')!)
    await waitFor(() => {
      expect(screen.getByTestId('continue-on-mac-notice')).toHaveTextContent('Continue on Mac')
    })
    expect(screen.queryByTestId('build-button')).not.toBeInTheDocument()
    expect(screen.queryByTestId('unlock-spec-button')).not.toBeInTheDocument()
  })

  it('advances past stage 1 in one-stage mode and approves a waiting non-final stage cleanly', async () => {
    let previewCallCount = 0
    let currentSpecStatus: 'ready' | 'in-progress' = 'ready'
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') {
        return Promise.resolve({
          docs: [
            {
              path: 'docs/spec/feat-multi.md',
              filename: 'feat-multi.md',
              title: 'Multi Stage Feature',
              spec_id: 'S320',
              spec_revision: 1,
              workflow_id: 'feature_development',
              workflow_run_mode: 'one_stage_at_a_time',
              status: currentSpecStatus,
              stage: currentSpecStatus === 'in-progress' ? 'in_progress' : 'ready',
              created_at: '2026-12-31T12:00:00Z',
              promoted_at: '2026-12-31T12:05:00Z',
              body: '- [ ] Complete all stages',
              acceptance_criteria: [{ text: 'Complete all stages', checked: false }],
            },
          ],
        })
      }
      if (path.includes('spawn-preflight')) return Promise.resolve({ conflicts: [] })
      if (path === '/specs/templates') return Promise.resolve({ templates: [] })
      if (path.includes('/tasks')) return Promise.resolve({ tasks: [] })
      return Promise.resolve({ repos: [] })
    })

    mockedApiPost.mockImplementation((path: string, body?: Record<string, unknown>) => {
      if (path.includes('/build?preview=true')) {
        previewCallCount += 1
        if (previewCallCount === 1) {
          return Promise.resolve({
            preview: true,
            run_id: 'run-multi-1',
            stage: {
              id: 'plan',
              name: 'Plan',
              index: 2,
              total: 5,
              provider: 'claude',
              files: [],
              approvals: ['plan'],
              estimated_cost: null,
            },
          })
        }
        if (previewCallCount === 2) {
          return Promise.resolve({
            preview: true,
            run_id: 'run-multi-1',
            approval_action: 'approve_stage',
            waiting_for_approval: true,
            stage: {
              id: 'plan',
              name: 'Plan',
              index: 2,
              total: 5,
              provider: 'claude',
              files: [],
              approvals: ['plan'],
              estimated_cost: null,
            },
            message: "Stage 'Plan' finished and is waiting for your approval.",
          })
        }
        return Promise.resolve({
          preview: true,
          run_id: 'run-multi-1',
          stage: {
            id: 'implement',
            name: 'Implement',
            index: 3,
            total: 5,
            provider: 'claude',
            files: ['src/new.py'],
            approvals: ['Stops after this stage and waits for your approval'],
            estimated_cost: null,
          },
        })
      }
      if (path.includes('/build') && body?.stage_id === 'plan' && previewCallCount === 2) {
        return Promise.resolve({
          agents: [],
          run_id: 'run-multi-1',
          stage_approved: 'plan',
          next_ready_stage_ids: ['implement'],
          message: "Approved stage 'Plan'. Ready for the next stage.",
        })
      }
      currentSpecStatus = 'in-progress'
      return Promise.resolve({
        agents: [`agent-${String(body?.stage_id || 'stage')}`],
        run_id: 'run-multi-1',
        message: 'Started stage.',
      })
    })

    renderSpecs()
    const card = await screen.findByText('Multi Stage Feature')
    fireEvent.click(card.closest('[data-testid="spec-card"]')!)

    // First Build click shows Stage 2 (Plan) from active run preview and sends stage_id='plan'.
    fireEvent.click(await screen.findByTestId('build-button'))
    const modal1 = await screen.findByTestId('workflow-stage-preview-modal')
    expect(modal1).toHaveTextContent('Next stage: Plan')
    fireEvent.click(screen.getByTestId('confirm-start-stage-button'))
    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith(
        `/specs/${encodeURIComponent('docs/spec/feat-multi.md')}/build`,
        expect.objectContaining({
          stage_id: 'plan',
          run_mode: 'one_stage_at_a_time',
        })
      )
    })

    // Second Build click shows Approve stage: Plan with Approve Plan button and succeeds without error styling.
    fireEvent.click(await screen.findByTestId('build-button'))
    const modal2 = await screen.findByTestId('workflow-stage-preview-modal')
    expect(modal2).toHaveTextContent('Approve stage: Plan')
    const approveBtn = screen.getByTestId('confirm-start-stage-button')
    expect(approveBtn).toHaveTextContent('Approve Plan')
    expect(approveBtn.className).toContain('min-h-[44px]')
    fireEvent.click(approveBtn)
    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith(
        `/specs/${encodeURIComponent('docs/spec/feat-multi.md')}/build`,
        expect.objectContaining({
          stage_id: 'plan',
          run_mode: 'one_stage_at_a_time',
          approve_stage: true,
        })
      )
      expect(screen.getByText(/Approved stage 'Plan'/i)).toBeInTheDocument()
    })
    const statusToast = screen.getByText(/Approved stage 'Plan'/i)
    expect(statusToast.closest('[class*="red"]')).toBeNull()

    // Third Build click shows Stage 3 (Implement) with refreshed file list src/new.py and sends stage_id='implement'.
    fireEvent.click(await screen.findByTestId('build-button'))
    const modal3 = await screen.findByTestId('workflow-stage-preview-modal')
    expect(modal3).toHaveTextContent('Next stage: Implement')
    expect(modal3).toHaveTextContent('src/new.py')
    fireEvent.click(screen.getByTestId('confirm-start-stage-button'))
    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith(
        `/specs/${encodeURIComponent('docs/spec/feat-multi.md')}/build`,
        expect.objectContaining({
          stage_id: 'implement',
          run_mode: 'one_stage_at_a_time',
        })
      )
    })
    const lastBuildBody = mockedApiPost.mock.calls.at(-1)?.[1] as Record<string, unknown> | undefined
    expect(lastBuildBody?.approve_stage).not.toBe(true)
  })

  it('Agree and start run never sends approve_stage and shows 409 detail when a stage is waiting', async () => {
    const waitingServerDigest = '3'.repeat(64)
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/specs') {
        return Promise.resolve({
          docs: [
            {
              path: 'docs/spec/feat-ud-wait.md',
              filename: 'feat-ud-wait.md',
              title: 'Waiting Plan Unattended',
              spec_id: 'S321',
              spec_revision: 1,
              workflow_id: 'feature_development',
              workflow_run_mode: 'until_done',
              status: 'in-progress',
              stage: 'in_progress',
              created_at: '2026-12-31T12:00:00Z',
              promoted_at: '2026-12-31T12:05:00Z',
              body: '- [ ] Complete all stages',
              acceptance_criteria: [{ text: 'Complete all stages', checked: false }],
            },
          ],
        })
      }
      if (path.includes('spawn-preflight')) return Promise.resolve({ conflicts: [] })
      if (path === '/specs/templates') return Promise.resolve({ templates: [] })
      if (path.includes('/tasks')) return Promise.resolve({ tasks: [] })
      return Promise.resolve({ repos: [] })
    })

    mockedApiPost.mockImplementation((path: string) => {
      if (path.includes('/build?preview=true')) {
        return Promise.resolve({
          preview: true,
          workflow_id: 'feature_development',
          run_mode: 'until_done',
          approval_action: 'approve_stage',
          waiting_for_approval: true,
          limits_summary: {
            summary_digest: waitingServerDigest,
          },
        })
      }
      return Promise.reject(
        new ApiError(
          409,
          JSON.stringify({
            detail: 'Approve the waiting stage first before starting an unattended run.',
            reason: 'waiting_stage_approval_required',
          })
        )
      )
    })

    renderSpecs()
    const card = await screen.findByText('Waiting Plan Unattended')
    fireEvent.click(card.closest('[data-testid="spec-card"]')!)

    fireEvent.click(await screen.findByTestId('build-button'))
    await screen.findByTestId('run-until-done-summary-modal')
    fireEvent.click(screen.getByTestId('agree-limits-checkbox'))
    fireEvent.click(screen.getByTestId('confirm-run-until-done-button'))

    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith(
        `/specs/${encodeURIComponent('docs/spec/feat-ud-wait.md')}/build`,
        expect.objectContaining({
          run_mode: 'until_done',
          agreed_summary_digest: waitingServerDigest,
        })
      )
    })
    const startBuildCall = mockedApiPost.mock.calls.find(
      ([calledPath]) =>
        calledPath === `/specs/${encodeURIComponent('docs/spec/feat-ud-wait.md')}/build`
    )
    const sentBody = startBuildCall?.[1] as Record<string, unknown> | undefined
    expect(sentBody?.approve_stage).not.toBe(true)
    expect(sentBody?.agreed_summary_digest).toBe(waitingServerDigest)
    expect(String(sentBody?.agreed_summary_digest)).not.toMatch(/^limits-/)
    await waitFor(() => {
      expect(
        screen.getByText('Approve the waiting stage first before starting an unattended run.')
      ).toBeInTheDocument()
    })
  })
})
