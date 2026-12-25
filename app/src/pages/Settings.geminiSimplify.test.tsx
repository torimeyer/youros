import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import Settings from './Settings'
import { useAppStore } from '../stores/app'

vi.mock('../lib/api', () => ({
  api: {
    get: vi.fn().mockResolvedValue({}),
    post: vi.fn().mockResolvedValue({}),
    put: vi.fn().mockResolvedValue({}),
    patch: vi.fn().mockResolvedValue({}),
  },
}))

vi.mock('../lib/pushNotifications', () => ({
  isPushSupported: vi.fn().mockReturnValue(false),
  isSubscribed: vi.fn().mockResolvedValue(false),
  subscribe: vi.fn().mockResolvedValue({ ok: false, reason: 'error' }),
  unsubscribe: vi.fn().mockResolvedValue(false),
}))

const { mockAddPersistentToast } = vi.hoisted(() => ({ mockAddPersistentToast: vi.fn() }))
vi.mock('../stores/notifications', () => {
  const state = { addPersistentToast: mockAddPersistentToast, toasts: [], notifications: [] }
  const useNotificationStore = Object.assign(
    (selector?: (s: typeof state) => unknown) => (selector ? selector(state) : state),
    { getState: () => state },
  )
  return { useNotificationStore, shouldSuppressAgentToast: () => false }
})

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

vi.mock('react-router-dom', async () => {
  const actual = await vi.importActual('react-router-dom')
  return { ...actual, useNavigate: () => vi.fn() }
})

import { api } from '../lib/api'

const mockedApiGet = vi.mocked(api.get)

interface MockBackendOptions {
  provider?: 'Anthropic' | 'Google Gemini'
  antigravity?: 'ready' | 'needs_sign_in' | 'not_installed' | 'unknown'
  geminiCliAvailable?: boolean
  geminiKeySaved?: boolean
  anthropicKeySaved?: boolean
  geminiStatusAvailable?: boolean
  geminiStatusEmail?: string | null
}

function mockSettingsApi(opts: MockBackendOptions = {}) {
  const {
    provider = 'Google Gemini',
    antigravity = 'ready',
    geminiCliAvailable = true,
    geminiKeySaved = true,
    anthropicKeySaved = true,
    geminiStatusAvailable = true,
    geminiStatusEmail = 'Configured via API Key',
  } = opts

  mockedApiGet.mockImplementation((path: string) => {
    if (path === '/settings') return Promise.resolve({ provider })
    if (path === '/settings/chat-backend-status') {
      return Promise.resolve({
        claude_code_available: true,
        gemini_cli_available: geminiCliAvailable,
        antigravity,
      })
    }
    if (path === '/secrets/key-status') {
      return Promise.resolve({
        google_oauth_available: false,
        google_connected: false,
        anthropic: anthropicKeySaved,
        gemini: geminiKeySaved,
        anthropic_source: anthropicKeySaved ? 'keychain' : 'none',
        gemini_source: geminiKeySaved ? 'keychain' : 'none',
      })
    }
    if (path === '/gemini/status') {
      return Promise.resolve({
        available: geminiStatusAvailable,
        email: geminiStatusEmail,
        api_error: null,
      })
    }
    return Promise.resolve({})
  })
}

function renderSettings() {
  useAppStore.setState({
    osName: 'yourOS',
    darkMode: false,
    accentColor: 'blue',
    enterpriseEnabled: false,
    features: [],
  })
  return render(
    <MemoryRouter>
      <Settings />
    </MemoryRouter>,
  )
}

describe('Settings: simplified Gemini setup', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockSettingsApi()
  })

  it('shows the ready Google plan card with one Recheck button and collapses fallback options by default when Antigravity is ready', async () => {
    renderSettings()

    await waitFor(() => {
      expect(screen.getByTestId('gemini-plan-status')).toHaveTextContent('Your Google plan is ready')
    })

    const setupSection = screen.getByTestId('api-key-setup-section')
    const recheckButtons = within(setupSection).getAllByRole('button', { name: /^Recheck$/i })
    expect(recheckButtons).toHaveLength(1)
    expect(screen.getByTestId('gemini-plan-recheck')).toBeInTheDocument()

    const otherToggle = screen.getByTestId('gemini-other-options-toggle')
    expect(otherToggle).toHaveAttribute('aria-expanded', 'false')
    expect(otherToggle).toHaveTextContent('Other ways to connect Gemini (CLI, API key, Google Cloud)')

    expect(screen.queryByTestId('gemini-cli-ready-indicator')).not.toBeInTheDocument()
    expect(screen.queryByTestId('gemini-advanced-toggle')).not.toBeInTheDocument()
    expect(screen.queryByLabelText('Google Gemini API key')).not.toBeInTheDocument()
    expect(within(setupSection).queryByRole('button', { name: /Save to Keychain/i })).not.toBeInTheDocument()
  })

  it('expands and collapses fallback Gemini options when clicking the Other ways toggle, with normal-case Recheck', async () => {
    renderSettings()

    const otherToggle = await screen.findByTestId('gemini-other-options-toggle')
    expect(otherToggle).toHaveAttribute('aria-expanded', 'false')

    fireEvent.click(otherToggle)
    expect(otherToggle).toHaveAttribute('aria-expanded', 'true')

    expect(screen.getByTestId('gemini-cli-ready-indicator')).toHaveTextContent('Gemini CLI is ready')
    const cliRecheck = screen.getByTestId('gemini-cli-recheck')
    expect(cliRecheck).toHaveTextContent('Recheck')
    expect(cliRecheck.className).not.toMatch(/\buppercase\b/)

    expect(screen.getByTestId('gemini-advanced-toggle')).toBeInTheDocument()
    expect(screen.getByLabelText('Google Gemini API key')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Save to Keychain/i })).toBeInTheDocument()

    fireEvent.click(otherToggle)
    expect(otherToggle).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByTestId('gemini-cli-ready-indicator')).not.toBeInTheDocument()
    expect(screen.queryByLabelText('Google Gemini API key')).not.toBeInTheDocument()
  })

  it('automatically shows fallback Gemini setup options without collapsing when Antigravity is not ready', async () => {
    mockSettingsApi({ antigravity: 'not_installed', geminiCliAvailable: false, geminiKeySaved: false })
    renderSettings()

    await waitFor(() => {
      expect(screen.getByTestId('gemini-plan-status')).toHaveTextContent('Antigravity is not installed')
    })

    expect(screen.queryByTestId('gemini-other-options-toggle')).not.toBeInTheDocument()
    expect(screen.getByTestId('gemini-cli-ready-indicator')).toBeInTheDocument()
    expect(screen.getByTestId('gemini-cli-recheck').className).not.toMatch(/\buppercase\b/)
    expect(screen.getByTestId('gemini-advanced-toggle')).toBeInTheDocument()
    expect(screen.getByLabelText('Google Gemini API key')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Save to Keychain/i })).toBeInTheDocument()
  })

  it('gives both Anthropic and Gemini API key inputs pr-10 without conflicting px-3 so the eye button never overlaps the placeholder', async () => {
    mockSettingsApi({ provider: 'Anthropic', antigravity: 'ready', anthropicKeySaved: true, geminiKeySaved: true })
    renderSettings()

    const anthropicInput = await screen.findByLabelText('Anthropic API key')
    expect(anthropicInput.className).toMatch(/\bpr-10\b/)
    expect(anthropicInput.className).toMatch(/\bpl-3\b/)
    expect(anthropicInput.className).not.toMatch(/\bpx-3\b/)

    const setupSection = screen.getByTestId('api-key-setup-section')
    fireEvent.click(within(setupSection).getByText('Google Gemini'))

    const otherToggle = await screen.findByTestId('gemini-other-options-toggle')
    fireEvent.click(otherToggle)

    const geminiInput = screen.getByLabelText('Google Gemini API key')
    expect(geminiInput.className).toMatch(/\bpr-10\b/)
    expect(geminiInput.className).toMatch(/\bpl-3\b/)
    expect(geminiInput.className).not.toMatch(/\bpx-3\b/)
  })

  it('shows Google plan ready without truncation on the Gemini provider card when Antigravity is ready', async () => {
    mockSettingsApi({
      antigravity: 'ready',
      geminiStatusAvailable: true,
      geminiStatusEmail: 'Configured via API Key',
    })
    renderSettings()

    const geminiCard = screen.getByTestId('provider-card-gemini')
    await waitFor(() => {
      expect(within(geminiCard).getByText('Google plan ready')).toBeInTheDocument()
    })
    expect(within(geminiCard).queryByText('Configured via API Key')).not.toBeInTheDocument()
    expect(within(geminiCard).getByText('Google plan ready').className).not.toMatch(/\btruncate\b/)
  })

  it('wraps Configured via API Key without truncate on the Gemini provider card when Antigravity is not ready', async () => {
    mockSettingsApi({
      antigravity: 'not_installed',
      geminiStatusAvailable: true,
      geminiStatusEmail: 'Configured via API Key',
    })
    renderSettings()

    const geminiCard = screen.getByTestId('provider-card-gemini')
    const statusText = await within(geminiCard).findByText('Configured via API Key')
    expect(statusText.className).not.toMatch(/\btruncate\b/)
  })

  it('never renders the Gemini other options toggle when Anthropic is selected', async () => {
    mockSettingsApi({ provider: 'Anthropic', antigravity: 'ready' })
    renderSettings()

    await waitFor(() => {
      expect(screen.getByLabelText('Anthropic API key')).toBeInTheDocument()
    })
    expect(screen.queryByTestId('gemini-other-options-toggle')).not.toBeInTheDocument()
  })
})
