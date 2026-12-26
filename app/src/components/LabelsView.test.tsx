import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor, fireEvent, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import LabelsView from './LabelsView'

// Mock the api module
vi.mock('../lib/api', () => ({
  api: {
    get: vi.fn(),
    post: vi.fn(),
    delete: vi.fn(),
    patch: vi.fn(),
    put: vi.fn(),
  },
}))

import { api } from '../lib/api'

const mockApi = api as unknown as {
  get: ReturnType<typeof vi.fn>
  post: ReturnType<typeof vi.fn>
  delete: ReturnType<typeof vi.fn>
  patch: ReturnType<typeof vi.fn>
}

const MOCK_LABELS = [
  { id: 'l1', name: 'Bug', color: '#ef4444', task_count: 3, open_count: 1, closed_count: 2 },
  { id: 'l2', name: 'Feature', color: '#22c55e', task_count: 1, open_count: 0, closed_count: 1 },
]

const MOCK_COLORS = [
  '#ef4444', '#f97316', '#eab308', '#22c55e', '#06b6d4',
  '#3b82f6', '#8b5cf6', '#ec4899', '#6366f1', '#14b8a6',
]

beforeEach(() => {
  vi.clearAllMocks()
  mockApi.get.mockImplementation((path: string) => {
    if (path === '/labels') return Promise.resolve({ labels: MOCK_LABELS })
    if (path === '/labels/colors') return Promise.resolve({ colors: MOCK_COLORS })
    return Promise.resolve({})
  })
})

describe('LabelsView', () => {
  it('shows loading state initially', () => {
    // Make the API hang so we can see loading
    mockApi.get.mockImplementation(() => new Promise(() => {}))
    render(<LabelsView />)
    expect(screen.getByText('Loading labels...')).toBeTruthy()
  })

  it('renders label names after loading', async () => {
    render(<LabelsView />)
    await waitFor(() => {
      expect(screen.getByText('Bug')).toBeTruthy()
      expect(screen.getByText('Feature')).toBeTruthy()
    })
  })

  it('uses plain task wording and never mentions needles', async () => {
    render(<LabelsView />)
    await waitFor(() => {
      expect(screen.getByText('Use labels to organize your tasks into groups.')).toBeTruthy()
    })
    expect(document.body.textContent?.toLowerCase()).not.toContain('needle')
  })

  it('shows open and total task counts on labels', async () => {
    render(<LabelsView />)
    await waitFor(() => {
      expect(screen.getByText('Bug')).toBeTruthy()
    })
    expect(screen.getByTestId('label-count-l1').textContent).toBe('1 open · 3 total')
    expect(screen.getByTestId('label-count-l2').textContent).toBe('0 open · 1 total')
  })

  it('shows empty state with starter labels button and no needles copy', async () => {
    mockApi.get.mockImplementation((path: string) => {
      if (path === '/labels') return Promise.resolve({ labels: [] })
      if (path === '/labels/colors') return Promise.resolve({ colors: MOCK_COLORS })
      return Promise.resolve({})
    })
    render(<LabelsView />)
    await waitFor(() => {
      expect(screen.getByText('No labels yet.')).toBeTruthy()
    })
    expect(screen.getByText('Create labels to organize your tasks into groups.')).toBeTruthy()
    expect(screen.getByRole('button', { name: /add 6 starter labels/i })).toBeTruthy()
    expect(document.body.textContent?.toLowerCase()).not.toContain('needle')
  })

  it('opens create form when "New label" is clicked', async () => {
    const user = userEvent.setup()
    render(<LabelsView />)
    await waitFor(() => screen.getByText('Bug'))

    await user.click(screen.getByText('New label'))
    expect(screen.getByPlaceholderText('Label name')).toBeTruthy()
    expect(screen.getByText('Create')).toBeTruthy()
  })

  it('creates a label through the form', async () => {
    const user = userEvent.setup()
    const onLabelsChanged = vi.fn()
    mockApi.post.mockResolvedValue({
      label: { id: 'l3', name: 'Docs', color: '#3b82f6', task_count: 0 },
    })

    render(<LabelsView onLabelsChanged={onLabelsChanged} />)
    await waitFor(() => screen.getByText('Bug'))

    await user.click(screen.getByText('New label'))
    const input = screen.getByPlaceholderText('Label name')
    await user.type(input, 'Docs')

    // Click a color swatch (the blue one, 6th color)
    const colorButtons = screen.getAllByTitle(/#/)
    await user.click(colorButtons[5]) // #3b82f6

    await user.click(screen.getByText('Create'))

    expect(mockApi.post).toHaveBeenCalledWith('/labels', {
      name: 'Docs',
      color: '#3b82f6',
    })
    expect(onLabelsChanged).toHaveBeenCalled()
  })

  it('calls onFilterByLabel when a label is clicked', async () => {
    const user = userEvent.setup()
    const onFilterByLabel = vi.fn()
    render(<LabelsView onFilterByLabel={onFilterByLabel} />)
    await waitFor(() => screen.getByText('Bug'))

    await user.click(screen.getByText('Bug'))
    expect(onFilterByLabel).toHaveBeenCalledWith('l1')
  })

  it('clears filter when active label is clicked again', async () => {
    const user = userEvent.setup()
    const onFilterByLabel = vi.fn()
    render(<LabelsView onFilterByLabel={onFilterByLabel} activeLabelId="l1" />)
    await waitFor(() => screen.getByText('Bug'))

    await user.click(screen.getByText('Bug'))
    expect(onFilterByLabel).toHaveBeenCalledWith(null)
  })

  it('pre-selects a default color so Create is disabled only when name is empty', async () => {
    const user = userEvent.setup()
    render(<LabelsView />)
    await waitFor(() => screen.getByText('Bug'))

    await user.click(screen.getByText('New label'))
    const createBtn = screen.getByText('Create')
    expect(createBtn).toBeDisabled()

    const input = screen.getByPlaceholderText('Label name')
    await user.type(input, 'Test')

    expect(createBtn).not.toBeDisabled()
  })

  it('shows preview pill while creating', async () => {
    const user = userEvent.setup()
    render(<LabelsView />)
    await waitFor(() => screen.getByText('Bug'))

    await user.click(screen.getByText('New label'))
    const input = screen.getByPlaceholderText('Label name')
    await user.type(input, 'Preview')

    // Select a color
    const colorButtons = screen.getAllByTitle(/#/)
    await user.click(colorButtons[0])

    expect(screen.getByText('Preview:')).toBeTruthy()
  })

  it('deletes a label when the delete button is clicked', async () => {
    const user = userEvent.setup()
    const onLabelsChanged = vi.fn()
    mockApi.delete.mockResolvedValue({})
    // Stub confirm so the test never shows a modal prompt.
    const originalConfirm = window.confirm
    window.confirm = vi.fn(() => true)

    render(<LabelsView onLabelsChanged={onLabelsChanged} />)
    await waitFor(() => screen.getByText('Bug'))

    const deleteButtons = screen.getAllByTitle('Delete label')
    await user.click(deleteButtons[0])

    expect(mockApi.delete).toHaveBeenCalledWith('/labels/l1')
    expect(onLabelsChanged).toHaveBeenCalled()
    window.confirm = originalConfirm
  })

  it('cancels the create form via the X button', async () => {
    const user = userEvent.setup()
    render(<LabelsView />)
    await waitFor(() => screen.getByText('Bug'))

    await user.click(screen.getByText('New label'))
    expect(screen.getByPlaceholderText('Label name')).toBeTruthy()

    // The cancel X button lives next to the Label name input. It does not
    // have a title, so find all close icons inside the create card and
    // click the one that belongs to it.
    const closeBtns = screen.getAllByRole('button').filter((b) => {
      const icon = b.querySelector('.material-symbols-outlined')
      return icon?.textContent?.trim() === 'close'
    })
    // The form's X button is the first close icon without a title.
    const cancelBtn = closeBtns.find((b) => !b.getAttribute('title'))
    expect(cancelBtn).toBeTruthy()
    await user.click(cancelBtn!)
    expect(screen.queryByPlaceholderText('Label name')).toBeNull()
  })

  it('cancels the create form when the user presses Escape', async () => {
    const user = userEvent.setup()
    render(<LabelsView />)
    await waitFor(() => screen.getByText('Bug'))

    await user.click(screen.getByText('New label'))
    const input = screen.getByPlaceholderText('Label name')
    await user.type(input, 'Will be cancelled')
    fireEvent.keyDown(input, { key: 'Escape' })

    expect(screen.queryByPlaceholderText('Label name')).toBeNull()
  })

  it('creates a label when the user presses Enter', async () => {
    const user = userEvent.setup()
    mockApi.post.mockResolvedValue({
      label: { id: 'l9', name: 'Quick', color: '#eab308', task_count: 0 },
    })
    render(<LabelsView />)
    await waitFor(() => screen.getByText('Bug'))

    await user.click(screen.getByText('New label'))
    const input = screen.getByPlaceholderText('Label name')
    await user.type(input, 'Quick')

    const colorButtons = screen.getAllByTitle(/#/)
    await user.click(colorButtons[2])

    fireEvent.keyDown(input, { key: 'Enter' })

    await waitFor(() => {
      expect(mockApi.post).toHaveBeenCalled()
    })
  })

  it('edits a label inline via PATCH /labels/:id', async () => {
    const user = userEvent.setup()
    const onLabelsChanged = vi.fn()
    mockApi.patch.mockResolvedValue({
      label: { id: 'l1', name: 'Critical Bug', color: '#3b82f6', task_count: 3, open_count: 1, closed_count: 2 },
    })

    render(<LabelsView onLabelsChanged={onLabelsChanged} />)
    await waitFor(() => screen.getByText('Bug'))

    const bugRow = screen.getByTestId('label-row-l1')
    await user.click(within(bugRow).getByTitle('Edit label'))

    const editInput = screen.getByTestId('edit-label-input-l1')
    await user.clear(editInput)
    await user.type(editInput, 'Critical Bug')

    const colorButtons = within(screen.getByTestId('label-row-l1')).getAllByTitle(/#/)
    await user.click(colorButtons[5]) // #3b82f6

    await user.click(within(screen.getByTestId('label-row-l1')).getByRole('button', { name: 'Save' }))

    await waitFor(() => {
      expect(mockApi.patch).toHaveBeenCalledWith('/labels/l1', {
        name: 'Critical Bug',
        color: '#3b82f6',
      })
    })
    expect(screen.getByText('Critical Bug')).toBeTruthy()
    expect(onLabelsChanged).toHaveBeenCalled()
  })

  it('merges a label into another label via POST /labels/merge', async () => {
    const user = userEvent.setup()
    const onLabelsChanged = vi.fn()
    mockApi.post.mockResolvedValue({
      result: 'merged',
      source_id: 'l2',
      target_id: 'l1',
      tasks_updated: 1,
    })

    render(<LabelsView onLabelsChanged={onLabelsChanged} />)
    await waitFor(() => screen.getByText('Feature'))

    const featureRow = screen.getByTestId('label-row-l2')
    await user.click(within(featureRow).getByTitle('Merge into another label'))

    const select = screen.getByTestId('merge-target-select-l2')
    await user.selectOptions(select, 'l1')
    await user.click(screen.getByTestId('confirm-merge-l2'))

    await waitFor(() => {
      expect(mockApi.post).toHaveBeenCalledWith('/labels/merge', {
        source_id: 'l2',
        target_id: 'l1',
      })
    })
    expect(onLabelsChanged).toHaveBeenCalled()
  })

  it('supports Select multiple, Select unused, and bulk delete via POST /labels/bulk-delete', async () => {
    const user = userEvent.setup()
    const onLabelsChanged = vi.fn()
    mockApi.post.mockResolvedValue({ result: 'deleted', deleted_count: 1 })

    render(<LabelsView onLabelsChanged={onLabelsChanged} />)
    await waitFor(() => screen.getByText('Bug'))

    await user.click(screen.getByRole('button', { name: /select multiple/i }))
    expect(screen.getByTestId('labels-bulk-bar')).toBeTruthy()

    // Feature has open_count === 0 so Select unused selects l2
    await user.click(screen.getByRole('button', { name: /select unused/i }))
    expect(screen.getByText('1 selected')).toBeTruthy()

    await user.click(screen.getByRole('button', { name: /delete selected \(1\)/i }))

    await waitFor(() => {
      expect(mockApi.post).toHaveBeenCalledWith('/labels/bulk-delete', {
        label_ids: ['l2'],
      })
    })
    expect(screen.queryByText('Feature')).toBeNull()
    expect(screen.getByText('Bug')).toBeTruthy()
    expect(onLabelsChanged).toHaveBeenCalled()
  })

  it('resets to 6 starter labels via POST /labels/reset-defaults after confirmation', async () => {
    const user = userEvent.setup()
    const onLabelsChanged = vi.fn()
    const starters = [
      { id: 's1', name: 'Bug', color: '#ef4444', task_count: 0, open_count: 0, closed_count: 0 },
      { id: 's2', name: 'Feature', color: '#22c55e', task_count: 0, open_count: 0, closed_count: 0 },
      { id: 's3', name: 'Personal', color: '#8b5cf6', task_count: 0, open_count: 0, closed_count: 0 },
      { id: 's4', name: 'Work', color: '#3b82f6', task_count: 0, open_count: 0, closed_count: 0 },
      { id: 's5', name: 'Blocked', color: '#f97316', task_count: 0, open_count: 0, closed_count: 0 },
      { id: 's6', name: 'Idea', color: '#eab308', task_count: 0, open_count: 0, closed_count: 0 },
    ]
    mockApi.post.mockResolvedValue({ labels: starters })

    render(<LabelsView onLabelsChanged={onLabelsChanged} />)
    await waitFor(() => screen.getByText('Bug'))

    await user.click(screen.getByRole('button', { name: /select multiple/i }))
    await user.click(screen.getByRole('button', { name: /reset to 6 starters/i }))
    expect(screen.getByTestId('reset-starters-confirm')).toBeTruthy()

    await user.click(screen.getByRole('button', { name: /confirm reset/i }))

    await waitFor(() => {
      expect(mockApi.post).toHaveBeenCalledWith('/labels/reset-defaults', { replace: true })
    })
    expect(screen.getByText('Personal')).toBeTruthy()
    expect(screen.getByText('Idea')).toBeTruthy()
    expect(onLabelsChanged).toHaveBeenCalled()
  })

  it('shows search input when more than 8 labels exist and filters rows', async () => {
    const user = userEvent.setup()
    const manyLabels = Array.from({ length: 10 }, (_, idx) => ({
      id: `m${idx}`,
      name: idx === 4 ? 'Zebra Special' : `Label ${idx + 1}`,
      color: '#3b82f6',
      task_count: idx,
      open_count: idx,
      closed_count: 0,
    }))
    mockApi.get.mockImplementation((path: string) => {
      if (path === '/labels') return Promise.resolve({ labels: manyLabels })
      if (path === '/labels/colors') return Promise.resolve({ colors: MOCK_COLORS })
      return Promise.resolve({})
    })

    render(<LabelsView />)
    await waitFor(() => screen.getByTestId('labels-search-input'))

    await user.type(screen.getByTestId('labels-search-input'), 'zebra')
    expect(screen.getByText('Zebra Special')).toBeTruthy()
    expect(screen.queryByText('Label 1')).toBeNull()
  })
})

describe('LabelsView - Label all button', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockApi.get.mockImplementation((path: string) => {
      if (path === '/labels') return Promise.resolve({ labels: MOCK_LABELS })
      if (path === '/labels/colors') return Promise.resolve({ colors: MOCK_COLORS })
      return Promise.resolve({})
    })
  })

  it('renders a "Label all" button in the toolbar', async () => {
    render(<LabelsView />)
    await waitFor(() => screen.getByText('Bug'))
    expect(screen.getByRole('button', { name: /label all/i })).toBeTruthy()
  })

  it('calls POST /tasks/backfill-labels when "Label all" is clicked', async () => {
    const user = userEvent.setup()
    mockApi.post.mockResolvedValue({ processed: 2, labeled: 2, total_open: 4 })

    render(<LabelsView />)
    await waitFor(() => screen.getByText('Bug'))

    await user.click(screen.getByRole('button', { name: /label all/i }))

    await waitFor(() => {
      expect(mockApi.post).toHaveBeenCalledWith('/tasks/backfill-labels')
    })
  })

  it('shows busy state while labeling is in progress', async () => {
    const user = userEvent.setup()
    let resolve: (v: unknown) => void
    mockApi.post.mockReturnValue(new Promise((r) => { resolve = r }))

    render(<LabelsView />)
    await waitFor(() => screen.getByText('Bug'))

    await user.click(screen.getByRole('button', { name: /label all/i }))

    expect(screen.getByRole('button', { name: /labeling/i })).toBeTruthy()
    expect(screen.getByRole('button', { name: /labeling/i })).toBeDisabled()

    resolve!({ processed: 0, labeled: 0, total_open: 0 })
  })

  it('shows result count after labeling completes', async () => {
    const user = userEvent.setup()
    mockApi.post.mockResolvedValue({ processed: 3, labeled: 3, total_open: 5 })

    render(<LabelsView />)
    await waitFor(() => screen.getByText('Bug'))

    await user.click(screen.getByRole('button', { name: /label all/i }))

    await waitFor(() => {
      expect(screen.getByText(/labeled 3/i)).toBeTruthy()
    })
  })

  it('does not claim tasks are labeled when none matched (UAT item 10)', async () => {
    const user = userEvent.setup()
    // Processed 2 unlabeled tasks but matched no label for either. The old copy
    // showed "Labeled 0 items." / "already labeled", which read as success.
    mockApi.post.mockResolvedValue({ processed: 2, labeled: 0, total_open: 4 })

    render(<LabelsView />)
    await waitFor(() => screen.getByText('Bug'))

    await user.click(screen.getByRole('button', { name: /label all/i }))

    await waitFor(() => {
      expect(screen.getByText(/no matching labels for 2/i)).toBeTruthy()
    })
    expect(screen.queryByText(/already has labels/i)).toBeNull()
    expect(screen.queryByText(/labeled 0/i)).toBeNull()
  })

  it('calls onLabelsChanged after labeling completes', async () => {
    const user = userEvent.setup()
    const onLabelsChanged = vi.fn()
    mockApi.post.mockResolvedValue({ processed: 2, labeled: 1, total_open: 3 })

    render(<LabelsView onLabelsChanged={onLabelsChanged} />)
    await waitFor(() => screen.getByText('Bug'))

    await user.click(screen.getByRole('button', { name: /label all/i }))

    await waitFor(() => {
      expect(onLabelsChanged).toHaveBeenCalled()
    })
  })

  it('shows an error message when labeling fails', async () => {
    const user = userEvent.setup()
    mockApi.post.mockRejectedValue(new Error('No API key'))

    render(<LabelsView />)
    await waitFor(() => screen.getByText('Bug'))

    await user.click(screen.getByRole('button', { name: /label all/i }))

    await waitFor(() => {
      expect(screen.getByText(/No API key/i)).toBeTruthy()
    })
  })
})
