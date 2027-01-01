import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import UpdateAvailableButton from './UpdateAvailableButton'
import { useUpgradeStatusFeed, useUpgradeStatusStore } from '../hooks/useUpgradeStatus'
import { enterDemoMode, exitDemoMode } from '../lib/demoMode'

vi.mock('../lib/api', () => ({
  api: {
    get: vi.fn(),
    post: vi.fn(),
  },
}))

import { api } from '../lib/api'

const mockedApiGet = vi.mocked(api.get)
const mockedApiPost = vi.mocked(api.post)

function UpdateButtonWithFeed({ variant }: { variant: 'topbar' | 'sidebar' }) {
  useUpgradeStatusFeed()
  return <UpdateAvailableButton variant={variant} />
}

describe('UpdateAvailableButton', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useUpgradeStatusStore.getState().reset()
    exitDemoMode()
  })

  afterEach(() => {
    exitDemoMode()
    useUpgradeStatusStore.getState().reset()
  })

  it('renders nothing when yourOS and ostk are up to date', async () => {
    mockedApiGet.mockResolvedValue({
      youros: { current: 'v5.20.0', latest: 'v5.20.0', behind: false, commits_behind: 0 },
      ostk: { current: '7.7.7', latest: '7.7.7', behind: false },
    })

    const { container } = render(<UpdateButtonWithFeed variant="topbar" />)
    await waitFor(() => expect(mockedApiGet).toHaveBeenCalledWith('/upgrade/status'))
    expect(container.firstChild).toBeNull()
  })

  it('renders nothing in Demo Mode even if an update exists', async () => {
    enterDemoMode()
    mockedApiGet.mockResolvedValue({
      youros: { current: 'v5.20.0', latest: 'v5.21.0', behind: true, commits_behind: 4 },
      ostk: { current: '7.7.6', latest: '7.7.7', behind: true },
    })

    const { container } = render(<UpdateButtonWithFeed variant="topbar" />)
    expect(container.firstChild).toBeNull()
    expect(mockedApiGet).not.toHaveBeenCalled()
  })

  it('shows the topbar Update available pill and triggers POST /upgrade/run for both targets', async () => {
    mockedApiGet.mockResolvedValue({
      youros: { current: 'v5.20.0', latest: 'v5.21.0', behind: true, commits_behind: 3 },
      ostk: { current: '7.7.6', latest: '7.7.7', behind: true },
    })
    mockedApiPost.mockResolvedValue({
      success: true,
      message: 'yourOS updated successfully. Restart yourOS to apply the update.',
    })

    render(<UpdateButtonWithFeed variant="topbar" />)

    const btn = await screen.findByTestId('topbar-update-available-btn')
    expect(btn).toBeInTheDocument()

    fireEvent.click(btn)
    const popover = screen.getByTestId('update-available-popover')
    expect(popover).toHaveTextContent('yourOS: 3 new updates ready')
    expect(popover).toHaveTextContent('ostk: v7.7.7 available')

    fireEvent.click(screen.getByTestId('update-now-btn'))

    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith('/upgrade/run', { target: 'both' })
    })
    expect(await screen.findByTestId('update-result-message')).toHaveTextContent(
      'yourOS updated successfully'
    )

    fireEvent.click(screen.getByTestId('update-dismiss-btn'))
    expect(screen.queryByTestId('update-available-popover')).not.toBeInTheDocument()
  })

  it('shows sidebar variant and displays an error with retry when update fails', async () => {
    mockedApiGet.mockResolvedValue({
      youros: { current: 'v5.20.0', latest: 'v5.20.1', behind: true, commits_behind: 1 },
      ostk: { current: '7.7.7', latest: '7.7.7', behind: false },
    })
    mockedApiPost.mockResolvedValue({
      success: false,
      message: 'Error updating myOS: local changes would be overwritten',
    })

    render(<UpdateButtonWithFeed variant="sidebar" />)

    const btn = await screen.findByTestId('sidebar-update-available-btn')
    fireEvent.click(btn)
    expect(screen.getByTestId('update-available-popover')).toHaveTextContent(
      'yourOS: 1 new update ready'
    )

    fireEvent.click(screen.getByTestId('update-now-btn'))

    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith('/upgrade/run', { target: 'myos' })
    })
    expect(await screen.findByTestId('update-error-message')).toHaveTextContent(
      'local changes would be overwritten'
    )
    expect(screen.getByTestId('update-now-btn')).toHaveTextContent('Try again')
  })
})
