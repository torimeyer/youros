/**
 * Regression tests for settings integration.
 * These verify that settings changes propagate correctly across components.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, within, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter, useNavigate } from 'react-router-dom'
import { useAppStore } from '../stores/app'
import { Layout } from '../components/Layout'
import { Sidebar } from '../components/Sidebar'
import Settings from './Settings'
import { api } from '../lib/api'
import { setRemoteSessionActive } from '../lib/remoteCsrf'

// Mock child components for Layout tests
vi.mock('../components/ChatPanel', () => ({
  ChatPanel: () => <div data-testid="chat-panel" />,
}))

vi.mock('../lib/api', () => ({
  api: {
    get: vi.fn().mockResolvedValue({ active: [] }),
    post: vi.fn().mockResolvedValue({}),
    put: vi.fn().mockResolvedValue({}),
    patch: vi.fn().mockResolvedValue({}),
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

function renderSidebar() {
  return render(
    <MemoryRouter>
      <Sidebar />
    </MemoryRouter>
  )
}

function renderLayout() {
  return render(
    <MemoryRouter>
      <Layout />
    </MemoryRouter>
  )
}

describe('Settings integration: Dark mode', () => {
  beforeEach(() => {
    useAppStore.setState({ darkMode: true, chatOpen: false, chatWidth: 380, isResizing: false, accentColor: 'blue' })
  })

  afterEach(() => {
    document.documentElement.removeAttribute('data-theme')
    document.documentElement.style.removeProperty('--color-accent')
  })

  it('sets data-theme="dark" on documentElement when darkMode is true', () => {
    renderLayout()
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark')
  })

  it('sets data-theme="light" on documentElement when darkMode is false', () => {
    useAppStore.setState({ darkMode: false })
    renderLayout()
    expect(document.documentElement.getAttribute('data-theme')).toBe('light')
  })

  it('updates data-theme when darkMode toggles', () => {
    renderLayout()
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark')

    useAppStore.getState().toggleDarkMode()
    // Re-render to trigger effect
    renderLayout()
    expect(document.documentElement.getAttribute('data-theme')).toBe('light')
  })
})

describe('Settings integration: Accent color', () => {
  beforeEach(() => {
    useAppStore.setState({ accentColor: 'blue', darkMode: true, chatOpen: false, chatWidth: 380, isResizing: false })
  })

  afterEach(() => {
    document.documentElement.removeAttribute('data-theme')
    document.documentElement.style.removeProperty('--color-accent')
  })

  it('sets --color-accent CSS variable to blue hex when accent is blue', () => {
    renderLayout()
    const value = document.documentElement.style.getPropertyValue('--color-accent')
    expect(value).toBe('#3b82f6')
  })

  it('sets --color-accent CSS variable to pink hex when accent is pink', () => {
    useAppStore.setState({ accentColor: 'pink' })
    renderLayout()
    const value = document.documentElement.style.getPropertyValue('--color-accent')
    expect(value).toBe('#ec4899')
  })

  it('sets --color-accent CSS variable to purple hex when accent is purple', () => {
    useAppStore.setState({ accentColor: 'purple' })
    renderLayout()
    const value = document.documentElement.style.getPropertyValue('--color-accent')
    expect(value).toBe('#8b5cf6')
  })

  it('sets --color-accent CSS variable to cyan hex when accent is cyan', () => {
    useAppStore.setState({ accentColor: 'cyan' })
    renderLayout()
    const value = document.documentElement.style.getPropertyValue('--color-accent')
    expect(value).toBe('#06b6d4')
  })

  it('sets --color-accent CSS variable to orange hex when accent is orange', () => {
    useAppStore.setState({ accentColor: 'orange' })
    renderLayout()
    const value = document.documentElement.style.getPropertyValue('--color-accent')
    expect(value).toBe('#f97316')
  })
})

describe('Settings integration: Feature toggles in Sidebar', () => {
  beforeEach(() => {
    // Expand sidebar groups so items inside collapsible groups are rendered.
    // The 'integrations' group defaults to collapsed for new users (calm-sidebar,
    // commit 006a57da). Seed localStorage to start expanded so assertions
    // on items inside integrations work correctly.
    localStorage.setItem('sidebar-group-collapsed', JSON.stringify({ integrations: false }))
    useAppStore.setState({
      osName: 'yourOS',
      enterpriseEnabled: false,
      features: [
        { label: 'Chat', enabled: true },
        { label: 'Specs', enabled: true },
        { label: 'Backlog', enabled: true },
        { label: 'Agents', enabled: true },
        { label: 'Recall', enabled: true },
        { label: 'Activity', enabled: true },
        { label: 'Projects', enabled: true },
        { label: 'Cost Tracking', enabled: true },
      ],
    })
  })

  afterEach(() => {
    localStorage.removeItem('sidebar-group-collapsed')
  })

  it('hides Agents nav item when Agents feature is disabled', () => {
    useAppStore.setState({
      features: useAppStore.getState().features.map((f) =>
        f.label === 'Agents' ? { ...f, enabled: false } : f
      ),
    })
    renderSidebar()
    expect(screen.queryByText('Agents')).not.toBeInTheDocument()
  })

  it('hides Projects nav item when Projects feature is disabled', () => {
    useAppStore.setState({
      features: useAppStore.getState().features.map((f) =>
        f.label === 'Projects' ? { ...f, enabled: false } : f
      ),
    })
    renderSidebar()
    expect(screen.queryByText('Projects')).not.toBeInTheDocument()
  })

  it('Activity is not in the primary nav regardless of feature flag', () => {
    // Activity lives in the bottom utility nav, not in the primary nav.
    // Ensure it does not appear in the primary nav group even when enabled.
    useAppStore.setState({
      features: useAppStore.getState().features.map((f) =>
        f.label === 'Activity' ? { ...f, enabled: true } : f
      ),
    })
    renderSidebar()
    const primaryNav = screen.getByTestId('primary-nav')
    expect(within(primaryNav).queryByText('Activity')).not.toBeInTheDocument()
  })

  it('always shows Home and Settings regardless of feature toggles', () => {
    useAppStore.setState({
      features: useAppStore.getState().features.map((f) => ({ ...f, enabled: false })),
    })
    renderSidebar()
    expect(screen.getByText('Home')).toBeInTheDocument()
    expect(screen.getByText('Settings')).toBeInTheDocument()
  })

  it('shows Core items when all features are enabled', () => {
    renderSidebar()
    expect(screen.getByText('Projects')).toBeInTheDocument()
    expect(screen.getByText('Recall')).toBeInTheDocument()
    expect(screen.getByText('Agents')).toBeInTheDocument()
  })

  it('re-enabling a feature shows the nav item again', () => {
    // Start with Agents disabled
    useAppStore.setState({
      features: useAppStore.getState().features.map((f) =>
        f.label === 'Agents' ? { ...f, enabled: false } : f
      ),
    })
    const { unmount } = renderSidebar()
    expect(screen.queryByText('Agents')).not.toBeInTheDocument()
    unmount()

    // Re-enable Agents
    useAppStore.setState({
      features: useAppStore.getState().features.map((f) =>
        f.label === 'Agents' ? { ...f, enabled: true } : f
      ),
    })
    renderSidebar()
    expect(screen.getByText('Agents')).toBeInTheDocument()
  })
})

describe('Settings integration: OS name in Sidebar', () => {
  beforeEach(() => {
    useAppStore.setState({
      osName: 'yourOS',
      features: [
        { label: 'Chat', enabled: true },
        { label: 'Backlog', enabled: true },
        { label: 'Agents', enabled: true },
        { label: 'Activity', enabled: true },
        { label: 'Projects', enabled: true },
        { label: 'Drive', enabled: true },
        { label: 'Calendar', enabled: true },
        { label: 'Gmail', enabled: true },
        { label: 'Slack', enabled: true },
        { label: 'GitHub', enabled: true },
        { label: 'Automations', enabled: false },
        { label: 'Cost Tracking', enabled: true },
      ],
    })
  })

  it('Sidebar displays the osName from the store', () => {
    renderSidebar()
    expect(screen.getByText('yourOS')).toBeInTheDocument()
  })

  it('Sidebar updates when osName changes', () => {
    useAppStore.setState({ osName: 'MyCustomOS' })
    renderSidebar()
    expect(screen.getByText('MyCustomOS')).toBeInTheDocument()
  })
})

function SettingsHashDriver() {
  const navigate = useNavigate()
  return (
    <>
      <button type="button" data-testid="go-phone-access" onClick={() => navigate('/settings#section-phone-access')}>
        Go phone access
      </button>
      <button type="button" data-testid="go-memory" onClick={() => navigate('/settings#memory')}>
        Go memory
      </button>
      <Settings />
    </>
  )
}

describe('Settings integration: hash navigation and cross-model delegation', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    window.location.hash = ''
    vi.mocked(api.get).mockImplementation((path: string) => {
      if (path === '/settings') {
        return Promise.resolve({ allow_auto_cross_model_delegation: false })
      }
      if (path === '/memory') return Promise.resolve({ content: '- Prefers plain language' })
      return Promise.resolve({})
    })
    vi.mocked(api.patch).mockResolvedValue({})
  })

  it('switches to Preferences tab on #memory and #section-phone-access including dynamic hash changes', async () => {
    render(
      <MemoryRouter initialEntries={['/settings']}>
        <SettingsHashDriver />
      </MemoryRouter>,
    )

    // Starts on Connections tab so Preferences grid is hidden.
    expect(screen.getByTestId('preferences-masonry-grid').className).toContain('hidden')

    fireEvent.click(screen.getByTestId('go-phone-access'))
    await waitFor(() => {
      expect(screen.getByTestId('preferences-masonry-grid').className).not.toContain('hidden')
    })

    // Switch back to Connections manually, then navigate to #memory dynamically.
    const connectionsBtn = screen.getAllByRole('button').find((b) => b.textContent?.trim() === 'Connections')
    if (connectionsBtn) fireEvent.click(connectionsBtn)
    expect(screen.getByTestId('preferences-masonry-grid').className).toContain('hidden')

    fireEvent.click(screen.getByTestId('go-memory'))
    await waitFor(() => {
      expect(screen.getByTestId('preferences-masonry-grid').className).not.toContain('hidden')
    })
  })

  it('persists allow_auto_cross_model_delegation toggle via PATCH /settings', async () => {
    render(
      <MemoryRouter initialEntries={['/settings#memory']}>
        <Settings />
      </MemoryRouter>,
    )

    const toggle = await screen.findByTestId('cross-model-delegation-toggle')
    expect(toggle).toHaveAttribute('aria-checked', 'false')

    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-checked', 'true')
    expect(vi.mocked(api.patch)).toHaveBeenCalledWith('/settings', {
      allow_auto_cross_model_delegation: true,
    })
  })

  it('hides Mac-only Phone Access and Delete All Data in remote sessions while keeping them on local Mac', () => {
    setRemoteSessionActive(false)
    const { unmount } = render(
      <MemoryRouter initialEntries={['/settings#memory']}>
        <Settings />
      </MemoryRouter>,
    )
    expect(screen.getByTestId('phone-access-settings')).toBeInTheDocument()
    expect(screen.getByTestId('delete-all-data-button')).toBeInTheDocument()
    expect(screen.queryByTestId('remote-disconnect-card')).not.toBeInTheDocument()
    unmount()

    setRemoteSessionActive(true)
    try {
      render(
        <MemoryRouter initialEntries={['/settings#memory']}>
          <Settings />
        </MemoryRouter>,
      )
      expect(screen.queryByTestId('phone-access-settings')).not.toBeInTheDocument()
      expect(screen.queryByTestId('delete-all-data-button')).not.toBeInTheDocument()
      expect(screen.getByTestId('remote-disconnect-card')).toBeInTheDocument()
    } finally {
      setRemoteSessionActive(false)
    }
  })
})
