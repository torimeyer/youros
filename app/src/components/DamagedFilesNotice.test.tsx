import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import DamagedFilesNotice from './DamagedFilesNotice'
import { resetHostPlatformCacheForTests } from '../lib/hostPlatformCopy'

vi.mock('../lib/api', () => ({ api: { get: vi.fn(), post: vi.fn() } }))
import { api } from '../lib/api'

const get = vi.mocked(api.get)
const post = vi.mocked(api.post)
const damaged = (file: string) => ({ file, path: `/data/${file}`, kept_at: `/data/${file}.corrupt.1`, found_at: null })

describe('DamagedFilesNotice', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    resetHostPlatformCacheForTests()
  })

  it.each([
    ['an empty list', () => get.mockResolvedValue([])],
    ['an unexpected answer', () => get.mockResolvedValue({})],
    ['a failed load', () => get.mockRejectedValue(new Error('down'))],
  ])('shows nothing for %s', async (_name, setup) => {
    setup()
    const { container } = render(<DamagedFilesNotice />)
    await waitFor(() => expect(get).toHaveBeenCalledWith('/damaged-files'))
    await Promise.resolve()
    expect(container).toBeEmptyDOMElement()
  })

  it('explains each file, and only start or workflow records say nothing new will start', async () => {
    get.mockResolvedValue(['start_records.json', 'workflows.json', 'S7.json', 'task_source.json'].map(damaged))
    render(<DamagedFilesNotice />)
    const notices = await screen.findAllByTestId('damaged-file-notice')
    expect(notices).toHaveLength(4)
    notices.forEach((n) => expect(n).toHaveTextContent('The original is safe at /data/'))
    expect(notices[0]).toHaveTextContent('Nothing new will start from it')
    expect(notices[1]).toHaveTextContent('Nothing new will start from it')
    expect(notices[2]).toHaveTextContent('Some progress for plan S7 was damaged')
    expect(notices[2]).not.toHaveTextContent('Nothing new will start')
    expect(notices[3]).not.toHaveTextContent('Nothing new will start')
  })

  it('asks before starting fresh, then refreshes', async () => {
    get.mockResolvedValueOnce([damaged('start_records.json')]).mockResolvedValue([])
    post.mockResolvedValue({ ok: true })
    render(<DamagedFilesNotice />)
    const button = await screen.findByRole('button', { name: /Start fresh/ })
    expect(button).toHaveClass('min-h-[44px]')
    fireEvent.click(button)
    expect(post).not.toHaveBeenCalled()
    fireEvent.click(screen.getByTestId('confirm-modal-confirm'))
    await waitFor(() => expect(screen.queryByTestId('damaged-file-notice')).not.toBeInTheDocument())
    expect(post).toHaveBeenCalledWith('/damaged-files/start-fresh', { file: 'start_records.json' })
  })

  it('does nothing on cancel, and says why when starting fresh fails', async () => {
    get.mockResolvedValue([damaged('start_records.json')])
    post.mockRejectedValue(new Error('Mac approval was denied or timed out.'))
    render(<DamagedFilesNotice />)
    fireEvent.click(await screen.findByRole('button', { name: /Start fresh/ }))
    fireEvent.click(screen.getByTestId('confirm-modal-cancel'))
    expect(post).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: /Start fresh/ }))
    fireEvent.click(screen.getByTestId('confirm-modal-confirm'))
    expect(await screen.findByRole('alert')).toHaveTextContent('Mac approval was denied or timed out.')
    expect(screen.getByTestId('damaged-file-notice')).toBeInTheDocument()
  })

  it.each([
    ['Mac', 'your Mac will ask you to approve.'],
    ['Windows', 'your Windows PC will ask you to approve.'],
    ['Linux', 'your Linux computer will ask you to approve.'],
    [null, 'this computer will ask you to approve.'],
  ] as const)(
    'shows honest host approval wording in the confirmation modal when platform_label=%s',
    async (platformLabel, expectedPhrase) => {
      get.mockImplementation(async (path: string) => {
        if (path === '/damaged-files') return [damaged('start_records.json')]
        if (path === '/health') {
          return {
            status: 'ok',
            ...(platformLabel !== null ? { platform_label: platformLabel } : {}),
          }
        }
        return {}
      })

      render(<DamagedFilesNotice />)
      const button = await screen.findByRole('button', { name: /Start fresh/ })
      fireEvent.click(button)

      const dialog = await screen.findByRole('dialog')
      expect(dialog).toHaveTextContent(expectedPhrase)
      if (platformLabel !== 'Mac') {
        expect(dialog).not.toHaveTextContent(/your Mac/i)
      }
      expect(get).not.toHaveBeenCalledWith('/secrets/approval/status')
    },
  )
})
