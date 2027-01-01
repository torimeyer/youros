import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MobileProjectPill } from './MobileProjectPill'
import { ACTIVE_REPO_CHANGED_EVENT } from './RepoSwitcher'
import { api, ApiError } from '../lib/api'
import { useAppStore } from '../stores/app'

vi.mock('../lib/api', async () => {
  const actual = await vi.importActual<typeof import('../lib/api')>('../lib/api')
  return {
    ...actual,
    api: {
      get: vi.fn(),
      post: vi.fn(),
    },
  }
})

describe('MobileProjectPill', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    useAppStore.setState({ activeRepoPath: '/Users/dev/claude/torios' })
  })

  it('renders a 44px-tall project pill with active project basename and switches project in 1 tap', async () => {
    vi.mocked(api.get).mockResolvedValue({
      active_repo_path: '/Users/dev/claude/torios',
      repos: [
        {
          name: 'torios',
          path: '/Users/dev/claude/torios',
          is_active: true,
          branch: 'main',
          ostk_initialized: true,
          ostk_socket_live: true,
        },
        {
          name: 'pepper-runway',
          path: '/Users/dev/claude/pepper-runway',
          is_active: false,
          branch: 'main',
          ostk_initialized: true,
          ostk_socket_live: false,
        },
      ],
    })
    vi.mocked(api.post).mockResolvedValue({
      active_repo_path: '/Users/dev/claude/pepper-runway',
      ostk_initialized: true,
      ostk_socket_live: false,
    })

    const changedEvents: CustomEvent[] = []
    const onRepoChanged = (e: Event) => changedEvents.push(e as CustomEvent)
    window.addEventListener(ACTIVE_REPO_CHANGED_EVENT, onRepoChanged)

    try {
      render(<MobileProjectPill />)

      const pill = screen.getByTestId('mobile-project-pill')
      expect(pill.className).toContain('min-h-[44px]')
      expect(pill).toHaveTextContent('torios')

      fireEvent.click(pill)

      const option = await screen.findByTestId('mobile-project-option-pepper-runway')
      expect(option.className).toContain('min-h-[44px]')
      fireEvent.click(option)

      await waitFor(() => {
        expect(api.post).toHaveBeenCalledWith('/projects/active-repo', {
          path: '/Users/dev/claude/pepper-runway',
        })
        expect(useAppStore.getState().activeRepoPath).toBe('/Users/dev/claude/pepper-runway')
      })

      expect(changedEvents).toHaveLength(1)
      expect(changedEvents[0].detail).toEqual({
        path: '/Users/dev/claude/pepper-runway',
        ostk_initialized: true,
        ostk_socket_live: false,
      })
      expect(screen.queryByTestId('mobile-project-sheet')).toBeNull()
    } finally {
      window.removeEventListener(ACTIVE_REPO_CHANGED_EVENT, onRepoChanged)
    }
  })

  it('switches to read-only or hides gracefully when /projects/repos returns 403 on view or interact phones', async () => {
    vi.mocked(api.get).mockRejectedValue(new ApiError(403, '{"detail":"Forbidden"}'))

    const { unmount } = render(<MobileProjectPill />)

    await waitFor(() => {
      const pill = screen.getByTestId('mobile-project-pill')
      expect(pill).toHaveAttribute('data-readonly', 'true')
    })

    const readOnlyPill = screen.getByTestId('mobile-project-pill')
    expect(readOnlyPill).toHaveTextContent('torios')
    fireEvent.click(readOnlyPill)
    expect(screen.queryByTestId('mobile-project-sheet')).toBeNull()
    unmount()

    vi.mocked(api.get).mockRejectedValue(new ApiError(403, '{"detail":"Forbidden"}'))
    render(<MobileProjectPill hideWhenForbidden />)
    await waitFor(() => {
      expect(screen.queryByTestId('mobile-project-pill')).toBeNull()
    })
  })
})
