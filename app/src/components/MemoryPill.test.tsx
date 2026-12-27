import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor, fireEvent } from '@testing-library/react'
import { BrowserRouter } from 'react-router-dom'
import MemoryPill from './MemoryPill'
import { useAppStore } from '../stores/app'

vi.mock('../lib/api', () => ({
  api: { get: vi.fn() },
}))

const mockNavigate = vi.fn()
vi.mock('react-router-dom', async () => {
  const actual = await vi.importActual('react-router-dom')
  return { ...actual, useNavigate: () => mockNavigate }
})

import { api } from '../lib/api'
const mockApi = api as { get: ReturnType<typeof vi.fn> }

function Wrapper({ children }: { children: React.ReactNode }) {
  return <BrowserRouter>{children}</BrowserRouter>
}

describe('MemoryPill', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useAppStore.setState({ chatOpen: true })
  })

  it('renders brain icon and "N remembered" label', async () => {
    mockApi.get.mockResolvedValue({ bullet_count: 3, file_exists: true })
    render(<MemoryPill />, { wrapper: Wrapper })
    const pill = await screen.findByTestId('memory-pill')
    expect(pill).toBeInTheDocument()
    expect(pill).toHaveTextContent('🧠')
    expect(pill).toHaveTextContent('3 remembered')
  })

  it('closes chat and navigates to /settings#memory on click when no drawer callback is provided', async () => {
    mockApi.get.mockResolvedValue({ bullet_count: 5, file_exists: true })
    render(<MemoryPill />, { wrapper: Wrapper })
    const pill = await screen.findByTestId('memory-pill')
    fireEvent.click(pill)
    expect(useAppStore.getState().chatOpen).toBe(false)
    expect(mockNavigate).toHaveBeenCalledWith('/settings#memory')
  })

  it('calls onOpenDrawer instead of navigating when provided and reflects aria-expanded', async () => {
    const onOpenDrawer = vi.fn()
    mockApi.get.mockResolvedValue({ bullet_count: 4, file_exists: true })
    const { rerender } = render(
      <MemoryPill onOpenDrawer={onOpenDrawer} isOpen={false} />,
      { wrapper: Wrapper },
    )
    const pill = await screen.findByTestId('memory-pill')
    expect(pill).toHaveAttribute('aria-expanded', 'false')
    fireEvent.click(pill)
    expect(onOpenDrawer).toHaveBeenCalledTimes(1)
    expect(mockNavigate).not.toHaveBeenCalled()

    rerender(<MemoryPill onOpenDrawer={onOpenDrawer} isOpen={true} />)
    expect(screen.getByTestId('memory-pill')).toHaveAttribute('aria-expanded', 'true')
  })

  it('refetches /memory/count when refreshKey changes', async () => {
    mockApi.get
      .mockResolvedValueOnce({ bullet_count: 2, file_exists: true })
      .mockResolvedValueOnce({ bullet_count: 6, file_exists: true })
    const { rerender } = render(<MemoryPill refreshKey={0} />, { wrapper: Wrapper })
    expect(await screen.findByTestId('memory-pill')).toHaveTextContent('2 remembered')

    rerender(<MemoryPill refreshKey={1} />)
    await waitFor(() => {
      expect(screen.getByTestId('memory-pill')).toHaveTextContent('6 remembered')
    })
    expect(mockApi.get).toHaveBeenCalledTimes(2)
  })

  it('does not render when bullet count is 0', async () => {
    mockApi.get.mockResolvedValue({ bullet_count: 0, file_exists: true })
    render(<MemoryPill />, { wrapper: Wrapper })
    await waitFor(() => expect(mockApi.get).toHaveBeenCalledWith('/memory/count'))
    expect(screen.queryByTestId('memory-pill')).not.toBeInTheDocument()
  })

  it('does not render when file is missing', async () => {
    mockApi.get.mockResolvedValue({ bullet_count: 0, file_exists: false })
    render(<MemoryPill />, { wrapper: Wrapper })
    await waitFor(() => expect(mockApi.get).toHaveBeenCalledWith('/memory/count'))
    expect(screen.queryByTestId('memory-pill')).not.toBeInTheDocument()
  })

  it('does not render when api call fails', async () => {
    mockApi.get.mockRejectedValue(new Error('network error'))
    render(<MemoryPill />, { wrapper: Wrapper })
    await waitFor(() => expect(mockApi.get).toHaveBeenCalledWith('/memory/count'))
    expect(screen.queryByTestId('memory-pill')).not.toBeInTheDocument()
  })

  it('has correct tooltip text', async () => {
    mockApi.get.mockResolvedValue({ bullet_count: 1, file_exists: true })
    render(<MemoryPill />, { wrapper: Wrapper })
    const pill = await screen.findByTestId('memory-pill')
    expect(pill).toHaveAttribute('title', 'Things I remember about you. Click to edit.')
  })

  it('calls /memory/count on mount', async () => {
    mockApi.get.mockResolvedValue({ bullet_count: 2, file_exists: true })
    render(<MemoryPill />, { wrapper: Wrapper })
    await waitFor(() => expect(mockApi.get).toHaveBeenCalledWith('/memory/count'))
  })
})
