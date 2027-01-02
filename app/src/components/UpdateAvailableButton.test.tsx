import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import UpdateAvailableButton from './UpdateAvailableButton'
import {
  fetchUpgradeStatus,
  useUpgradeStatusFeed,
  useUpgradeStatusStore,
} from '../hooks/useUpgradeStatus'
import { enterDemoMode, exitDemoMode } from '../lib/demoMode'

vi.mock('../lib/api', () => ({
  api: {
    get: vi.fn(),
    post: vi.fn(),
  },
}))

const { mockOpenExternalUrl } = vi.hoisted(() => ({
  mockOpenExternalUrl: vi.fn(async () => {}),
}))

vi.mock('../lib/nativeBridge', () => ({
  openExternalUrl: (url: string) => mockOpenExternalUrl(url),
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

  it('desktop mode with only yourOS behind opens download_url via openExternalUrl and avoids double vv prefix', async () => {
    mockedApiGet.mockResolvedValue({
      youros: {
        current: 'v5.20.2',
        latest: 'v5.20.3',
        behind: true,
        mode: 'desktop',
        download_url: 'https://github.com/torimeyer/youros/releases/download/v5.20.3/yourOS-v5.20.3-arm64.dmg',
        release_url: 'https://github.com/torimeyer/youros/releases/tag/v5.20.3',
        check_status: 'success',
      },
      ostk: { current: '7.7.7', latest: '7.7.7', behind: false },
    })

    render(<UpdateButtonWithFeed variant="topbar" />)

    const btn = await screen.findByTestId('topbar-update-available-btn')
    expect(btn.className).toContain('pointer-coarse:min-h-[44px]')
    fireEvent.click(btn)

    const popover = screen.getByTestId('update-available-popover')
    expect(popover.className).toContain('fixed right-3 top-14 sm:absolute sm:right-0 sm:top-full sm:mt-2')
    expect(popover).toHaveTextContent('yourOS: v5.20.3 available (you have v5.20.2)')
    expect(popover.textContent).not.toContain('vv5.')

    const closeBtn = screen.getByLabelText('Close update menu')
    expect(closeBtn.className).toContain('pointer-coarse:min-w-[44px]')
    expect(closeBtn.className).toContain('pointer-coarse:min-h-[44px]')

    const downloadBtn = screen.getByTestId('download-update-btn')
    expect(downloadBtn).toHaveTextContent('Download update')
    expect(screen.queryByTestId('update-now-btn')).not.toBeInTheDocument()

    fireEvent.click(downloadBtn)
    expect(mockOpenExternalUrl).toHaveBeenCalledWith(
      'https://github.com/torimeyer/youros/releases/download/v5.20.3/yourOS-v5.20.3-arm64.dmg'
    )
    expect(mockedApiPost).not.toHaveBeenCalled()
  })

  it('only ostk behind shows Update ostk and targets ostk only', async () => {
    mockedApiGet.mockResolvedValue({
      youros: {
        current: '5.20.2',
        latest: '5.20.2',
        behind: false,
        mode: 'desktop',
        check_status: 'success',
      },
      ostk: { current: '7.7.6', latest: 'v7.7.8', behind: true },
    })
    mockedApiPost.mockResolvedValue({ success: true, message: 'ostk updated.' })

    render(<UpdateButtonWithFeed variant="topbar" />)
    fireEvent.click(await screen.findByTestId('topbar-update-available-btn'))

    const popover = screen.getByTestId('update-available-popover')
    expect(popover).toHaveTextContent('ostk: v7.7.8 available')
    expect(popover.textContent).not.toContain('vv7.')
    expect(screen.queryByTestId('download-update-btn')).not.toBeInTheDocument()

    const updateBtn = screen.getByTestId('update-now-btn')
    expect(updateBtn).toHaveTextContent('Update ostk')
    fireEvent.click(updateBtn)

    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith('/upgrade/run', { target: 'ostk' })
    })
  })

  it('desktop mode with BOTH yourOS and ostk behind shows both actions and preserves yourOS state after ostk updates', async () => {
    mockedApiGet
      .mockResolvedValueOnce({
        youros: {
          current: '5.20.2',
          latest: '5.20.3',
          behind: true,
          mode: 'desktop',
          release_url: 'https://github.com/torimeyer/youros/releases/tag/v5.20.3',
          check_status: 'success',
        },
        ostk: { current: '7.7.6', latest: '7.7.7', behind: true },
      })
      .mockResolvedValue({
        youros: {
          current: '5.20.2',
          latest: '5.20.3',
          behind: true,
          mode: 'desktop',
          release_url: 'https://github.com/torimeyer/youros/releases/tag/v5.20.3',
          check_status: 'success',
        },
        ostk: { current: '7.7.7', latest: '7.7.7', behind: false },
      })
    mockedApiPost.mockResolvedValue({ success: true, message: 'ostk updated to 7.7.7.' })

    render(<UpdateButtonWithFeed variant="topbar" />)
    fireEvent.click(await screen.findByTestId('topbar-update-available-btn'))

    const downloadBtn = screen.getByTestId('download-update-btn')
    const updateBtn = screen.getByTestId('update-now-btn')
    expect(downloadBtn).toHaveTextContent('Download yourOS update')
    expect(updateBtn).toHaveTextContent('Update ostk')

    fireEvent.click(downloadBtn)
    expect(mockOpenExternalUrl).toHaveBeenCalledWith(
      'https://github.com/torimeyer/youros/releases/tag/v5.20.3'
    )

    fireEvent.click(updateBtn)
    await waitFor(() => {
      expect(mockedApiPost).toHaveBeenCalledWith('/upgrade/run', { target: 'ostk' })
    })
    expect(await screen.findByTestId('update-result-message')).toHaveTextContent('ostk updated')
    // yourOS remains behind after ostk finishes updating
    expect(useUpgradeStatusStore.getState().status?.youros?.behind).toBe(true)
    expect(useUpgradeStatusStore.getState().status?.ostk?.behind).toBe(false)
    expect(screen.getByTestId('download-update-btn')).toHaveTextContent('Download update')
  })

  it('deduplicates concurrent fetchUpgradeStatus requests', async () => {
    let resolveReq!: (value: unknown) => void
    mockedApiGet.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveReq = resolve
        })
    )

    const p1 = fetchUpgradeStatus()
    const p2 = fetchUpgradeStatus()
    const p3 = fetchUpgradeStatus()

    expect(mockedApiGet).toHaveBeenCalledTimes(1)
    expect(useUpgradeStatusStore.getState().checking).toBe(true)

    resolveReq({
      youros: { current: '5.20.2', latest: '5.20.2', behind: false, mode: 'desktop', check_status: 'success' },
      ostk: { current: '7.7.7', latest: '7.7.7', behind: false },
    })

    await Promise.all([p1, p2, p3])
    expect(useUpgradeStatusStore.getState().checking).toBe(false)
    expect(useUpgradeStatusStore.getState().status?.youros?.current).toBe('5.20.2')
  })
})
