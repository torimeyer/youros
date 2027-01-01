import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import MemoryDrawer, { parseMemoryItems, type DecisionRecord, type DecisionsLedgerResponse } from './MemoryDrawer'
import { useAppStore } from '../stores/app'

const mockNavigate = vi.fn()

vi.mock('react-router-dom', async () => {
  const actual = await vi.importActual<typeof import('react-router-dom')>('react-router-dom')
  return {
    ...actual,
    useNavigate: () => mockNavigate,
  }
})

vi.mock('../lib/api', () => ({
  api: {
    get: vi.fn(),
    post: vi.fn(),
  },
}))

import { api } from '../lib/api'

const mockApi = api as unknown as {
  get: ReturnType<typeof vi.fn>
  post: ReturnType<typeof vi.fn>
}

const SAMPLE_MEMORY = [
  '# Memory',
  '',
  '## Preferences',
  '- Prefers plain language <!-- added 2026-04-01T12:00:00Z -->',
  '',
  '## Facts',
  '- Lives in Chicago',
].join('\n')

function renderDrawer(props: {
  open: boolean
  onClose?: () => void
  onMutated?: () => void
  initialTab?: 'memory' | 'decisions'
  prefillDecision?: { key?: string; value?: string; reason?: string; sourceProvider?: string } | null
  onDecisionsChanged?: () => void
}) {
  return render(
    <MemoryRouter>
      <MemoryDrawer
        open={props.open}
        onClose={props.onClose ?? vi.fn()}
        onMutated={props.onMutated}
        initialTab={props.initialTab}
        prefillDecision={props.prefillDecision}
        onDecisionsChanged={props.onDecisionsChanged}
      />
    </MemoryRouter>,
  )
}

describe('parseMemoryItems', () => {
  it('parses markdown sections, provenance comments, and exact 0-based line indices', () => {
    const parsed = parseMemoryItems(SAMPLE_MEMORY)
    expect(parsed).toHaveLength(2)
    expect(parsed[0]).toMatchObject({
      text: 'Prefers plain language',
      section: 'Preferences',
      lineIndex: 3,
    })
    expect(parsed[0].added).toBeInstanceOf(Date)
    expect(parsed[1]).toMatchObject({
      text: 'Lives in Chicago',
      section: 'Facts',
      lineIndex: 6,
      added: null,
    })
  })
})

describe('MemoryDrawer', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useAppStore.setState({ chatOpen: true })
  })

  it('renders nothing when closed', () => {
    renderDrawer({ open: false })
    expect(screen.queryByTestId('memory-drawer')).not.toBeInTheDocument()
    expect(mockApi.get).not.toHaveBeenCalled()
  })

  it('loads and displays remembered items with section tags and mobile-safe input/button sizing', async () => {
    mockApi.get.mockResolvedValue({ content: SAMPLE_MEMORY })
    renderDrawer({ open: true })

    expect(await screen.findByText('Prefers plain language')).toBeInTheDocument()
    expect(screen.getByText('Lives in Chicago')).toBeInTheDocument()
    expect(screen.getByTestId('memory-item-section-0')).toHaveTextContent('Preferences')
    expect(screen.getByTestId('memory-item-section-1')).toHaveTextContent('Facts')
    expect(screen.getByTestId('memory-drawer-count')).toHaveTextContent('2')

    const input = screen.getByTestId('memory-add-input')
    expect(input.className).toContain('text-[16px]')
    expect(input.className).toContain('lg:text-sm')
    expect(screen.getByTestId('memory-forget-btn-0').className).toContain('min-h-[44px]')
  })

  it('adds a new bullet via POST /memory/bullet and triggers onMutated', async () => {
    const onMutated = vi.fn()
    mockApi.get
      .mockResolvedValueOnce({ content: SAMPLE_MEMORY })
      .mockResolvedValueOnce({ content: `${SAMPLE_MEMORY}\n- Drinks oat milk` })
    mockApi.post.mockResolvedValue({ ok: true })

    renderDrawer({ open: true, onMutated })
    await screen.findByText('Prefers plain language')

    fireEvent.change(screen.getByTestId('memory-add-input'), {
      target: { value: 'Drinks oat milk' },
    })
    fireEvent.click(screen.getByTestId('memory-add-submit'))

    await waitFor(() => {
      expect(mockApi.post).toHaveBeenCalledWith('/memory/bullet', {
        section: 'Facts',
        text: 'Drinks oat milk',
      })
    })
    expect(await screen.findByText('Drinks oat milk')).toBeInTheDocument()
    expect(onMutated).toHaveBeenCalledTimes(1)
  })

  it('forgets a single bullet by exact line_index and performs non-destructive Undo', async () => {
    const onMutated = vi.fn()
    const afterForget = '# Memory\n\n## Preferences\n\n## Facts\n- Lives in Chicago\n'
    const afterAddAndUndo =
      '# Memory\n\n## Preferences\n- Prefers plain language\n\n## Facts\n- Lives in Chicago\n- Newer fact\n'

    mockApi.get
      .mockResolvedValueOnce({ content: SAMPLE_MEMORY })
      .mockResolvedValueOnce({ content: afterForget })
      .mockResolvedValueOnce({ content: `${afterForget}- Newer fact\n` })
      .mockResolvedValueOnce({ content: afterAddAndUndo })
    mockApi.post.mockResolvedValue({ ok: true })

    renderDrawer({ open: true, onMutated })
    await screen.findByText('Prefers plain language')

    fireEvent.click(screen.getByTestId('memory-forget-btn-0'))

    await waitFor(() => {
      expect(mockApi.post).toHaveBeenCalledWith('/memory/user/remove-bullet', {
        bullet_text: 'Prefers plain language',
        line_index: 3,
      })
    })
    expect(await screen.findByTestId('memory-undo-banner')).toHaveTextContent(
      'Prefers plain language',
    )

    // Add a newer memory before clicking Undo to prove Undo is non-destructive.
    fireEvent.change(screen.getByTestId('memory-add-input'), {
      target: { value: 'Newer fact' },
    })
    fireEvent.click(screen.getByTestId('memory-add-submit'))
    await screen.findByText('Newer fact')

    fireEvent.click(screen.getByTestId('memory-undo-btn'))

    await waitFor(() => {
      expect(mockApi.post).toHaveBeenCalledWith('/memory/bullet', {
        section: 'Preferences',
        text: 'Prefers plain language',
      })
    })
    expect(screen.queryByTestId('memory-undo-banner')).not.toBeInTheDocument()
    expect(await screen.findByText('Prefers plain language')).toBeInTheDocument()
    expect(screen.getByText('Newer fact')).toBeInTheDocument()
    expect(onMutated).toHaveBeenCalledTimes(3)
  })

  it('stays open and shows empty state when 0 bullets are remembered', async () => {
    mockApi.get.mockResolvedValue({ content: '# Memory\n' })
    renderDrawer({ open: true })

    expect(await screen.findByText('Nothing remembered yet')).toBeInTheDocument()
    expect(screen.getByTestId('memory-drawer')).toBeInTheDocument()
    expect(screen.getByTestId('memory-add-input')).toBeInTheDocument()
  })

  it('closes chat, closes drawer, and navigates to /settings#memory from footer button', async () => {
    mockApi.get.mockResolvedValue({ content: SAMPLE_MEMORY })
    const onClose = vi.fn()
    renderDrawer({ open: true, onClose })
    await screen.findByText('Prefers plain language')

    fireEvent.click(screen.getByTestId('memory-open-settings-btn'))

    expect(useAppStore.getState().chatOpen).toBe(false)
    expect(onClose).toHaveBeenCalledTimes(1)
    expect(mockNavigate).toHaveBeenCalledWith('/settings#memory')
  })

  it('closes on Escape key and backdrop click', async () => {
    mockApi.get.mockResolvedValue({ content: SAMPLE_MEMORY })
    const onClose = vi.fn()
    renderDrawer({ open: true, onClose })
    await screen.findByText('Prefers plain language')

    fireEvent.keyDown(window, { key: 'Escape' })
    expect(onClose).toHaveBeenCalledTimes(1)

    fireEvent.click(screen.getByTestId('memory-drawer-backdrop'))
    expect(onClose).toHaveBeenCalledTimes(2)
  })

  describe('Decisions tab', () => {
    const ACTIVE_DECISION_1: DecisionRecord = {
      id: 'dec-1',
      key: 'Auth flow',
      normalized_key: 'auth-flow',
      value: 'Use passkeys with session cookies',
      reason: 'Simplifies mobile sign-in',
      status: 'active',
      pinned: true,
      revision: 2,
      source_provider: 'claude',
      timestamp: '2026-12-28T15:00:00Z',
    }

    const ACTIVE_DECISION_2: DecisionRecord = {
      id: 'dec-2',
      key: 'CSS framework',
      normalized_key: 'css-framework',
      value: 'Tailwind v4',
      status: 'active',
      pinned: false,
      revision: 1,
      source_provider: 'codex',
      timestamp: '2026-12-20T10:00:00Z',
    }

    const SUPERSEDED_DECISION: DecisionRecord = {
      id: 'dec-0',
      key: 'Auth flow',
      normalized_key: 'auth-flow',
      value: 'Use magic email links',
      status: 'superseded',
      pinned: false,
      revision: 1,
      source_provider: 'gemini',
      timestamp: '2026-12-18T09:00:00Z',
      superseded_at: '2026-12-28T15:00:00Z',
      superseded_by: 'dec-1',
    }

    const RETIRED_DECISION: DecisionRecord = {
      id: 'dec-3',
      key: 'Legacy cache',
      normalized_key: 'legacy-cache',
      value: 'Redis cluster',
      status: 'retired',
      pinned: false,
      revision: 2,
      source_provider: 'manual',
      timestamp: '2026-12-15T09:00:00Z',
    }

    const SAMPLE_LEDGER: DecisionsLedgerResponse = {
      active: [ACTIVE_DECISION_1, ACTIVE_DECISION_2],
      superseded: [SUPERSEDED_DECISION],
      retired: [RETIRED_DECISION],
      active_count: 2,
      superseded_count: 1,
      retired_count: 1,
      history_count: 2,
      mirror_path: '.ostk/DECISIONS.md',
    }

    it('lazy-fetches /decisions/ledger only when switching to Decisions tab and renders active cards and History accordion', async () => {
      mockApi.get.mockImplementation(async (path: string) => {
        if (path === '/memory') return { content: SAMPLE_MEMORY }
        if (path === '/decisions/ledger') return SAMPLE_LEDGER
        return {}
      })

      renderDrawer({ open: true })
      await screen.findByText('Prefers plain language')

      // Ledger must not be fetched while on Memory tab.
      expect(mockApi.get).not.toHaveBeenCalledWith('/decisions/ledger')

      fireEvent.click(screen.getByTestId('memory-drawer-tab-decisions'))

      await waitFor(() => {
        expect(mockApi.get).toHaveBeenCalledWith('/decisions/ledger')
      })

      expect(await screen.findByText('Use passkeys with session cookies')).toBeInTheDocument()
      expect(screen.getByText('Auth flow')).toBeInTheDocument()
      expect(screen.getByText('Simplifies mobile sign-in')).toBeInTheDocument()
      expect(screen.getByText('Tailwind v4')).toBeInTheDocument()
      expect(screen.getByTestId('memory-drawer-count')).toHaveTextContent('2')

      // History accordion starts collapsed and shows history_count = 2.
      const historyToggle = screen.getByTestId('decisions-history-toggle')
      expect(historyToggle).toHaveTextContent('History (2)')
      expect(screen.queryByText('Use magic email links')).not.toBeInTheDocument()

      fireEvent.click(historyToggle)
      expect(screen.getByText('Use magic email links')).toBeInTheDocument()
      expect(screen.getByText('Redis cluster')).toBeInTheDocument()
    })

    it('opens prefilled when initialTab="decisions" and prefillDecision are provided, and submits POST /decisions', async () => {
      const onDecisionsChanged = vi.fn()
      mockApi.get.mockResolvedValue(SAMPLE_LEDGER)
      mockApi.post.mockResolvedValue({
        ok: true,
        result: 'Saved',
        decision: {
          id: 'dec-new',
          key: 'Billing provider',
          normalized_key: 'billing-provider',
          value: 'Use Stripe Checkout for subscriptions',
          reason: 'PCI scope reduction',
          status: 'active',
          pinned: false,
          revision: 1,
          source_provider: 'claude',
          timestamp: '2027-01-01T12:00:00Z',
        },
        superseded_previous: false,
        previous_value: null,
      })

      renderDrawer({
        open: true,
        initialTab: 'decisions',
        prefillDecision: {
          key: 'Billing provider',
          value: 'Use Stripe Checkout for subscriptions',
          reason: 'PCI scope reduction',
          sourceProvider: 'claude',
        },
        onDecisionsChanged,
      })

      await screen.findByText('Use passkeys with session cookies')

      const keyInput = screen.getByTestId('decision-key-input') as HTMLInputElement
      const valueInput = screen.getByTestId('decision-value-input') as HTMLInputElement
      const reasonInput = screen.getByTestId('decision-reason-input') as HTMLInputElement

      expect(keyInput.value).toBe('Billing provider')
      expect(valueInput.value).toBe('Use Stripe Checkout for subscriptions')
      expect(reasonInput.value).toBe('PCI scope reduction')
      expect(keyInput.className).toContain('text-[16px]')
      expect(keyInput.className).toContain('min-h-[44px]')

      fireEvent.click(screen.getByTestId('decision-save-btn'))

      await waitFor(() => {
        expect(mockApi.post).toHaveBeenCalledWith('/decisions', {
          key: 'Billing provider',
          value: 'Use Stripe Checkout for subscriptions',
          reason: 'PCI scope reduction',
          source_provider: 'claude',
        })
      })
      expect(onDecisionsChanged).toHaveBeenCalledTimes(1)
    })

    it('shows inline amber supersede hint when typing or updating an existing active key', async () => {
      mockApi.get.mockResolvedValue(SAMPLE_LEDGER)
      renderDrawer({ open: true, initialTab: 'decisions' })
      await screen.findByText('Use passkeys with session cookies')

      // Form is collapsed behind + Add decision button initially.
      expect(screen.queryByTestId('decision-key-input')).not.toBeInTheDocument()
      const addBtn = screen.getByTestId('decisions-add-toggle')
      expect(addBtn.className).toContain('min-h-[44px]')
      fireEvent.click(addBtn)

      fireEvent.change(screen.getByTestId('decision-key-input'), {
        target: { value: 'auth flow' },
      })

      const hint = screen.getByTestId('decision-supersede-hint')
      expect(hint).toHaveTextContent('Supersedes current: Use passkeys with session cookies')

      // Clicking Update on another active card prefills the form for that key.
      fireEvent.click(screen.getByTestId('decision-update-btn-css-framework'))
      expect((screen.getByTestId('decision-key-input') as HTMLInputElement).value).toBe('CSS framework')
      expect(screen.getByTestId('decision-supersede-hint')).toHaveTextContent('Supersedes current: Tailwind v4')
    })

    it('pins and retires active decisions via POST /decisions/pin and POST /decisions/retire', async () => {
      const onDecisionsChanged = vi.fn()
      mockApi.get.mockResolvedValue(SAMPLE_LEDGER)
      mockApi.post.mockResolvedValue({ ok: true, active: SAMPLE_LEDGER.active })

      renderDrawer({ open: true, initialTab: 'decisions', onDecisionsChanged })
      await screen.findByText('Use passkeys with session cookies')

      const pinBtn = screen.getByTestId('decision-pin-btn-css-framework')
      expect(pinBtn.className).toContain('pointer-coarse:min-h-[44px]')
      fireEvent.click(pinBtn)

      await waitFor(() => {
        expect(mockApi.post).toHaveBeenCalledWith('/decisions/pin', {
          key: 'CSS framework',
          pinned: true,
        })
      })

      const retireBtn = screen.getByTestId('decision-retire-btn-css-framework')
      expect(retireBtn.className).toContain('pointer-coarse:min-h-[44px]')
      fireEvent.click(retireBtn)

      await waitFor(() => {
        expect(mockApi.post).toHaveBeenCalledWith('/decisions/retire', {
          key: 'CSS framework',
        })
      })

      expect(onDecisionsChanged).toHaveBeenCalledTimes(2)
    })
  })
})
