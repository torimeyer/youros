import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import MorePage from './MorePage'
import { useAppStore } from '../stores/app'
import { useRunningAgentsStore } from '../stores/runningAgents'
import { setRemoteSessionActive } from '../lib/remoteCsrf'

vi.mock('../lib/api', () => ({
  api: {
    get: vi.fn().mockResolvedValue({}),
    post: vi.fn().mockResolvedValue({}),
    patch: vi.fn().mockResolvedValue({}),
  },
}))

if (!window.matchMedia) {
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    value: vi.fn().mockImplementation((query: string) => ({
      matches: false,
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    })),
  })
}

function renderMorePage() {
  return render(
    <MemoryRouter initialEntries={['/more']}>
      <MorePage />
    </MemoryRouter>,
  )
}

describe('MorePage', () => {
  const originalFetch = globalThis.fetch

  beforeEach(() => {
    vi.clearAllMocks()
    setRemoteSessionActive(false)
    useAppStore.setState({ darkMode: true, activeRepoPath: '/Users/dev/yourOS' })
    useRunningAgentsStore.setState({ connected: true, count: 0, agents: [], lastUpdatedAt: null })
    globalThis.fetch = vi.fn().mockImplementation((url: string) => {
      if (url === '/api/health') {
        return Promise.resolve({ ok: true, json: async () => ({ status: 'ok' }) })
      }
      if (url === '/api/chat/tool-approvals/pending') {
        return Promise.resolve({ ok: true, json: async () => ({ approvals: [] }) })
      }
      return Promise.resolve({ ok: false, json: async () => ({}) })
    }) as unknown as typeof fetch
  })

  afterEach(() => {
    setRemoteSessionActive(false)
    globalThis.fetch = originalFetch
  })

  it('renders Workspace & Status card with RepoSwitcher, connection pill, and working theme toggle', async () => {
    renderMorePage()

    expect(screen.getByRole('heading', { name: 'More' })).toBeInTheDocument()
    expect(screen.getByTestId('repo-switcher')).toBeInTheDocument()
    expect(screen.getByTestId('more-connection-status')).toHaveTextContent('Connected')

    const themeBtn = screen.getByTestId('more-theme-toggle')
    expect(themeBtn.className).toContain('min-h-[44px]')
    expect(themeBtn).toHaveTextContent('Switch to light mode')

    fireEvent.click(themeBtn)
    expect(useAppStore.getState().darkMode).toBe(false)
    expect(screen.getByTestId('more-theme-toggle')).toHaveTextContent('Switch to dark mode')
  })

  it('renders Today at a glance link to Home and shows pending approvals badge when approvals exist', async () => {
    globalThis.fetch = vi.fn().mockImplementation((url: string) => {
      if (url === '/api/health') {
        return Promise.resolve({ ok: true, json: async () => ({ status: 'ok' }) })
      }
      if (url === '/api/chat/tool-approvals/pending') {
        return Promise.resolve({
          ok: true,
          json: async () => ({
            approvals: [
              { approval_id: 'a1', tool: 'run_command', summary: 'Run tests' },
              { approval_id: 'a2', tool: 'write_file', summary: 'Edit README' },
            ],
          }),
        })
      }
      return Promise.resolve({ ok: false, json: async () => ({}) })
    }) as unknown as typeof fetch

    renderMorePage()

    const todayLink = screen.getByTestId('more-today-link')
    expect(todayLink).toHaveAttribute('href', '/')
    expect(todayLink).toHaveTextContent("Today's Briefing and Wrap-Up")
    expect(todayLink).toHaveTextContent('Open Home dashboard')

    await waitFor(() => {
      expect(screen.getByTestId('more-pending-approvals-badge')).toHaveTextContent(
        '2 pending approvals',
      )
    })
  })

  it('renders all core navigation tiles plus Phone Access on local Mac', () => {
    renderMorePage()

    const expected: Array<[string, string, string]> = [
      ['more-tile-specs', '/specs', 'Specs'],
      ['more-tile-recall', '/transcripts', 'Recall'],
      ['more-tile-activity', '/activity', 'Activity'],
      ['more-tile-projects', '/projects', 'Projects'],
      ['more-tile-usage', '/costs', 'Usage'],
      ['more-tile-memory', '/settings#memory', 'Memory'],
      ['more-tile-settings', '/settings', 'Settings'],
      ['more-tile-releases', '/releases', "What's New"],
      ['more-tile-home', '/', 'Home Dashboard'],
      ['more-tile-phone-access', '/settings#section-phone-access', 'Phone Access'],
    ]

    for (const [testId, href, label] of expected) {
      const tile = screen.getByTestId(testId)
      expect(tile).toHaveAttribute('href', href)
      expect(tile).toHaveTextContent(label)
      expect(tile.className).toContain('min-h-[56px]')
    }

    // Layout already adds pb-16 lg:pb-0, so MorePage should not duplicate pb-16.
    expect(screen.getByTestId('more-page').className).not.toContain('pb-16')
  })

  it('omits Phone Access tile when opened in a remote paired phone session', () => {
    setRemoteSessionActive(true)
    renderMorePage()

    expect(screen.queryByTestId('more-tile-phone-access')).not.toBeInTheDocument()
    expect(screen.getByTestId('more-tile-settings')).toBeInTheDocument()
    expect(screen.getByTestId('more-tile-memory')).toBeInTheDocument()
  })
})
