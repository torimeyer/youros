import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import MemoryDrawer, { parseMemoryItems } from './MemoryDrawer'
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

function renderDrawer(props: { open: boolean; onClose?: () => void; onMutated?: () => void }) {
  return render(
    <MemoryRouter>
      <MemoryDrawer
        open={props.open}
        onClose={props.onClose ?? vi.fn()}
        onMutated={props.onMutated}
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
})
