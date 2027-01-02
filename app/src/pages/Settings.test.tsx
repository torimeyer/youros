import { describe, it, expect, vi, beforeEach } from 'vitest'
import fs from 'node:fs'
import { render, screen, fireEvent, waitFor, within, act } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import Settings from './Settings'
import { useAppStore } from '../stores/app'
import { enterDemoMode, exitDemoMode } from '../lib/demoMode'
import { useUpgradeStatusStore, fetchUpgradeStatus } from '../hooks/useUpgradeStatus'
import { ACTIVE_REPO_CHANGED_EVENT } from '../components/RepoSwitcher'

// Mock the api module
vi.mock('../lib/api', () => ({
  api: {
    get: vi.fn().mockResolvedValue({}),
    post: vi.fn().mockResolvedValue({}),
    put: vi.fn().mockResolvedValue({}),
    patch: vi.fn().mockResolvedValue({}),
    delete: vi.fn().mockResolvedValue({}),
  },
}))

// Mock push notifications module
vi.mock('../lib/pushNotifications', () => ({
  isPushSupported: vi.fn().mockReturnValue(false),
  isSubscribed: vi.fn().mockResolvedValue(false),
  subscribe: vi.fn().mockResolvedValue({ ok: false, reason: 'error' }),
  unsubscribe: vi.fn().mockResolvedValue(false),
}))

const {
  mockIsNativeIos,
  mockIsLikelyRemoteOrigin,
  mockApiFetch,
  mockRegisterNativeApnsPush,
  mockUnregisterNativeApnsPush,
  mockIsNativePushOptedOut,
  mockSetNativePushOptedOut,
  mockKeychainGet,
  mockOpenExternalUrl,
  mockClearAllRemoteClientState,
} = vi.hoisted(() => ({
  mockIsNativeIos: vi.fn(() => false),
  mockIsLikelyRemoteOrigin: vi.fn(() => false),
  mockApiFetch: vi.fn(),
  mockRegisterNativeApnsPush: vi.fn(async () => ({ ok: true })),
  mockUnregisterNativeApnsPush: vi.fn(async () => {}),
  mockIsNativePushOptedOut: vi.fn(async () => false),
  mockSetNativePushOptedOut: vi.fn(async () => {}),
  mockKeychainGet: vi.fn(async () => null as string | null),
  mockOpenExternalUrl: vi.fn(async () => {}),
  mockClearAllRemoteClientState: vi.fn(async () => {}),
}))

vi.mock('../lib/serverOrigin', async () => {
  const actual = await vi.importActual<typeof import('../lib/serverOrigin')>('../lib/serverOrigin')
  return {
    ...actual,
    isNativeIos: () => mockIsNativeIos(),
  }
})

vi.mock('../lib/remoteCsrf', async () => {
  const actual = await vi.importActual<typeof import('../lib/remoteCsrf')>('../lib/remoteCsrf')
  return {
    ...actual,
    isLikelyRemoteOrigin: () => mockIsLikelyRemoteOrigin(),
    apiFetch: (...args: unknown[]) =>
      mockApiFetch.getMockImplementation()
        ? mockApiFetch(...args)
        : actual.apiFetch(...(args as [string, RequestInit?])),
  }
})

vi.mock('../lib/nativeBridge', async () => {
  const actual = await vi.importActual<typeof import('../lib/nativeBridge')>('../lib/nativeBridge')
  return {
    ...actual,
    registerNativeApnsPush: (opts: Parameters<typeof actual.registerNativeApnsPush>[0]) =>
      mockRegisterNativeApnsPush(opts),
    unregisterNativeApnsPush: (fn: Parameters<typeof actual.unregisterNativeApnsPush>[0]) =>
      mockUnregisterNativeApnsPush(fn),
    isNativePushOptedOut: () => mockIsNativePushOptedOut(),
    setNativePushOptedOut: (optedOut: boolean) => mockSetNativePushOptedOut(optedOut),
    keychainGet: (key: string) => mockKeychainGet(key),
    openExternalUrl: (url: string) => mockOpenExternalUrl(url),
  }
})

vi.mock('../lib/remoteSessionCleanup', async () => {
  const actual = await vi.importActual<typeof import('../lib/remoteSessionCleanup')>(
    '../lib/remoteSessionCleanup',
  )
  return {
    ...actual,
    clearAllRemoteClientState: () => mockClearAllRemoteClientState(),
  }
})

// Mock notification store so Settings handler error toasts are observable (→2777 CHANGE 2).
// The mock must be CALLABLE: TopBar (rendered inside Settings) uses it as a
// hook with a selector, while the handlers reach it via getState(). A plain
// object here crashes every render in this file.
const { mockAddPersistentToast } = vi.hoisted(() => ({ mockAddPersistentToast: vi.fn() }))
vi.mock('../stores/notifications', () => {
  const state = { addPersistentToast: mockAddPersistentToast, toasts: [], notifications: [] }
  const useNotificationStore = Object.assign(
    (selector?: (s: typeof state) => unknown) => (selector ? selector(state) : state),
    { getState: () => state },
  )
  return { useNotificationStore, shouldSuppressAgentToast: () => false }
})

// jsdom does not provide window.matchMedia. Provide a minimal stub
// so the responsive detection in TopBar (rendered by Settings) does not crash.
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

import { api } from '../lib/api'
import {
  recordSettingsWriteStart,
  recordSettingsWriteSettled,
  resetSettingsWriteBarrier,
} from '../lib/settingsWriteBarrier'

const mockedApiPatch = vi.mocked(api.patch)
const mockedApiPost = vi.mocked(api.post)

// Mock useNavigate
vi.mock('react-router-dom', async () => {
  const actual = await vi.importActual('react-router-dom')
  return { ...actual, useNavigate: () => vi.fn() }
})

function renderSettings() {
  return render(
    <MemoryRouter>
      <Settings />
    </MemoryRouter>
  )
}

describe('Settings', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useUpgradeStatusStore.getState().reset()
    exitDemoMode()
    useAppStore.setState({
      osName: 'yourOS',
      darkMode: true,
      accentColor: 'blue',
      enterpriseEnabled: false,
      enterpriseSaving: false,
      enterpriseRuntimeReady: false,
      features: [
        { label: 'Chat', enabled: true },
        { label: 'Tasks', enabled: true },
        { label: 'Agents', enabled: true },
        { label: 'Activity', enabled: true },
        { label: 'Projects', enabled: true },
        { label: 'Specs', enabled: true },
        { label: 'Recall', enabled: true },
        { label: 'Cost Tracking', enabled: true },
      ],
    })
  })

  describe('Page header', () => {
    it('lists every section in one menu, grouped under Connections and Preferences', () => {
      renderSettings()
      const menu = within(screen.getByTestId('settings-menu'))
      expect(menu.getByText('Connections')).toBeInTheDocument()
      expect(menu.getByText('Preferences')).toBeInTheDocument()
      expect(menu.getAllByRole('button').map((b) => b.getAttribute('data-section'))).toEqual([
        'ai-accounts', 'apps',
        'instructions', 'safety', 'appearance', 'phone', 'general',
      ])
    })

    it('shows one section at a time and keeps unsaved edits when you move away', () => {
      const { container } = renderSettings()
      const visible = () =>
        [...container.querySelectorAll('[data-settings-group]')]
          .filter((el) => el.className !== 'hidden')
          .map((el) => el.getAttribute('data-settings-group'))
      expect(visible()).toEqual(['ai-accounts'])

      fireEvent.click(screen.getByRole('button', { name: 'AI behavior' }))
      expect(visible()).toEqual(['instructions'])
      const box = screen.getByTestId('standing-instructions-textarea') as HTMLTextAreaElement
      fireEvent.change(box, { target: { value: 'not saved yet' } })

      fireEvent.click(screen.getByRole('button', { name: 'Permissions & Safety' }))
      expect(visible()).toEqual(['safety'])
      expect(box.value).toBe('not saved yet')
    })

    it('has something to show in every section', () => {
      const { container } = renderSettings()
      const empty = [...container.querySelectorAll('[data-settings-group]')].filter((el) => !el.textContent?.trim())
      expect(empty.map((el) => el.getAttribute('data-settings-group'))).toEqual(['team'])
    })

    it('offers the same sections as a dropdown when space is tight', () => {
      const { container } = renderSettings()
      fireEvent.change(screen.getByTestId('settings-menu-select'), { target: { value: 'appearance' } })
      expect(container.querySelector('[data-settings-group="appearance"]')?.className).not.toBe('hidden')
    })
  })

  describe('Accent color picker', () => {
    it('updates accentColor in the store when a color is clicked', () => {
      renderSettings()
      // Find the pink color button (second dot)
      const colorDots = screen.getAllByRole('button').filter((btn) =>
        btn.className.includes('rounded-full') && btn.className.includes('bg-pink-500')
      )
      expect(colorDots.length).toBeGreaterThan(0)
      fireEvent.click(colorDots[0])
      expect(useAppStore.getState().accentColor).toBe('pink')
    })

    it('persists accent color change to API', () => {
      renderSettings()
      const colorDots = screen.getAllByRole('button').filter((btn) =>
        btn.className.includes('rounded-full') && btn.className.includes('bg-purple-500')
      )
      fireEvent.click(colorDots[0])
      expect(mockedApiPatch).toHaveBeenCalledWith('/settings', { accent_color: 'purple' })
    })

    it('accent color in store defaults to blue', () => {
      expect(useAppStore.getState().accentColor).toBe('blue')
    })
  })

  describe('OS Identifier', () => {
    it('reads osName from the store', () => {
      renderSettings()
      const input = screen.getByDisplayValue('yourOS')
      expect(input).toBeInTheDocument()
    })

    it('updates osName in the store on change', () => {
      renderSettings()
      const input = screen.getByDisplayValue('yourOS')
      fireEvent.change(input, { target: { value: 'MyOS' } })
      expect(useAppStore.getState().osName).toBe('MyOS')
    })

    it('persists osName to API on blur', () => {
      renderSettings()
      const input = screen.getByDisplayValue('yourOS')
      fireEvent.change(input, { target: { value: 'MyOS' } })
      fireEvent.blur(input)
      expect(mockedApiPatch).toHaveBeenCalledWith('/settings', { os_name: 'MyOS' })
    })

    // →2777 CHANGE 3: blur must not re-send what onChange already queued.
    it('blur skips the PATCH when onChange already queued the same value (→2777 CHANGE 3)', () => {
      renderSettings()
      const input = screen.getByDisplayValue('yourOS')
      // onChange queues the value; blur fires immediately after (navigate-away pattern).
      fireEvent.change(input, { target: { value: 'CustomOS' } })
      const patchCallsBeforeBlur = mockedApiPatch.mock.calls.length
      fireEvent.blur(input)
      // No additional PATCH from blur: it saw lastQueuedOsName === 'CustomOS' and skipped.
      expect(mockedApiPatch.mock.calls.length).toBe(patchCallsBeforeBlur)
    })

    it('blur DOES send a PATCH for a value that was never queued via onChange (→2777 CHANGE 3)', () => {
      // Simulate a value arriving in the store without going through onChange
      // (e.g. the module-level lastQueuedOsName was reset by a previous test cleanup).
      // Directly set the store so lastQueuedOsName is undefined for this fresh render.
      useAppStore.setState({ osName: 'DirectlySetOS' })
      renderSettings()
      const input = screen.getByDisplayValue('DirectlySetOS')
      // Blur without any onChange: value was never queued, so blur must send it.
      fireEvent.blur(input)
      expect(mockedApiPatch).toHaveBeenCalledWith('/settings', { os_name: 'DirectlySetOS' })
    })

    // →2777 CHANGE 2: a failed blur PATCH must surface a toast, not swallow the error.
    it('handleOsNameBlur shows a toast when the save fails (→2777 CHANGE 2)', async () => {
      mockAddPersistentToast.mockReset()
      mockedApiPatch.mockRejectedValueOnce(new Error('network error'))
      useAppStore.setState({ osName: 'yourOS' })
      renderSettings()
      const input = screen.getByDisplayValue('yourOS')
      // Blur with an unsent value so handleOsNameBlur actually fires the PATCH.
      fireEvent.blur(input)
      await waitFor(() => expect(mockAddPersistentToast).toHaveBeenCalledWith(
        expect.objectContaining({ title: "Couldn't save" })
      ))
    })
  })

  describe('API Key', () => {
    it('persists API key to keychain on Save click', () => {
      renderSettings()
      const input = screen.getByPlaceholderText('Paste API key (sk-ant-xxxx...)')
      fireEvent.change(input, { target: { value: 'sk-ant-test123' } })
      const saveBtn = screen.getByText('Save to Keychain')
      fireEvent.click(saveBtn)
      expect(mockedApiPost).toHaveBeenCalledWith('/secrets', { key: 'ANTHROPIC_API_KEY', value: 'sk-ant-test123' })
    })

    it('toggles API key visibility', () => {
      renderSettings()
      const input = screen.getByPlaceholderText('Paste API key (sk-ant-xxxx...)')
      expect(input).toHaveAttribute('type', 'password')

      // Find the visibility toggle button (the one inside the API key section)
      const visToggle = input.parentElement?.querySelector('button')
      expect(visToggle).toBeTruthy()
      fireEvent.click(visToggle!)
      expect(input).toHaveAttribute('type', 'text')
    })

    it('shows both Gemini key paths (AI Studio and Google Cloud) when Gemini is selected', () => {
      renderSettings()
      // Switch to the Gemini tab inside the unified AI Accounts card.
      fireEvent.click(screen.getByTestId('provider-tab-gemini'))

      // Cloud setup instructions are behind the Advanced toggle (collapsed by default).
      // Expand it first, then verify both paths still appear.
      const toggle = screen.getByTestId('gemini-advanced-toggle')
      expect(toggle).toBeInTheDocument()
      fireEvent.click(toggle)
      expect(screen.getByTestId('gemini-key-help')).toBeInTheDocument()
      expect(screen.getByText(/Google AI Studio/i)).toBeInTheDocument()
      expect(screen.getByText(/Google Cloud project/i)).toBeInTheDocument()
      // Users must be told to enable the Generative Language API FIRST,
      // otherwise the restriction dropdown is empty when they try to lock
      // the key down.
      expect(screen.getByText(/Enable/)).toBeInTheDocument()
      expect(screen.getAllByText(/Generative Language API/i).length).toBeGreaterThan(0)
    })
  })

  describe('Notification toggles', () => {
    it('persists notification changes to API', () => {
      renderSettings()
      // Find the notification toggle buttons
      const agentCompleteRow = screen.getByText('Agent Complete').closest('div')
      const toggle = agentCompleteRow?.querySelector('button')
      expect(toggle).toBeTruthy()
      fireEvent.click(toggle!)

      expect(mockedApiPatch).toHaveBeenCalledWith('/settings', expect.objectContaining({
        notifications: expect.objectContaining({ 'Agent Complete': false }),
      }))
    })

    it('toggles quiet hours and persists', () => {
      renderSettings()
      const quietHoursLabel = screen.getByText('Quiet Hours')
      const container = quietHoursLabel.closest('div[class*="flex items-center justify-between"]')
      const toggle = container?.querySelector('button')
      expect(toggle).toBeTruthy()
      fireEvent.click(toggle!)

      expect(mockedApiPatch).toHaveBeenCalledWith('/settings', { quiet_hours_enabled: false })
    })

    it('hydrates quiet hours toggle from quiet_hours_enabled when quiet_hours is absent', async () => {
      vi.mocked(api.get).mockImplementation((path: string) => {
        if (path === '/settings') return Promise.resolve({ quiet_hours_enabled: false })
        return Promise.resolve({})
      })
      try {
        renderSettings()
        await waitFor(() => {
          expect(screen.getByTestId('quiet-hours-toggle')).toHaveAttribute('aria-checked', 'false')
        })
      } finally {
        vi.mocked(api.get).mockResolvedValue({})
      }
    })
  })

  describe('Data management', () => {
    it('import and export buttons are no longer shown (feature removed)', () => {
      renderSettings()
      expect(screen.queryByText('Import Config')).not.toBeInTheDocument()
      expect(screen.queryByText('Export Config')).not.toBeInTheDocument()
    })
  })

  describe('GitHub and Atlassian setup cards in Connections', () => {
    it('hides Slack and Atlassian pills and skips /slack/status when enterpriseEnabled is false', async () => {
      const mockedApiGet = vi.mocked(api.get)
      renderSettings()
      await waitFor(() => {
        expect(screen.getByTestId('pill-google')).toBeInTheDocument()
        expect(screen.getByTestId('pill-github')).toBeInTheDocument()
      })
      expect(screen.queryByTestId('pill-slack')).not.toBeInTheDocument()
      expect(screen.queryByTestId('pill-atlassian')).not.toBeInTheDocument()
      expect(mockedApiGet.mock.calls.some(([u]) => u === '/slack/status')).toBe(false)
    })

    it('renders Work mode card in Preferences without Power user mode, disables toggle while saving, and live-fetches Work statuses after PATCH resolves', async () => {
      let resolvePatch!: (v: unknown) => void
      mockedApiPatch.mockImplementationOnce(
        () => new Promise((res) => { resolvePatch = res })
      )
      const mockedApiGet = vi.mocked(api.get)
      mockedApiGet.mockImplementation((path: string) => {
        if (path === '/slack/status') return Promise.resolve({ connected: true, team_name: 'Acme' })
        if (path === '/atlassian/status') return Promise.resolve({ connected: true, email: 'alex@acme.com' })
        return Promise.resolve({})
      })

      try {
        renderSettings()
        fireEvent.click(screen.getByRole('button', { name: 'AI behavior' }))

        expect(screen.queryByTestId('power-user-toggle')).not.toBeInTheDocument()
        expect(screen.queryByText('Power user mode')).not.toBeInTheDocument()
        expect(screen.queryByTestId('feature-toggle-ostk')).not.toBeInTheDocument()

        const card = screen.getByTestId('enterprise-extension-card')
        expect(within(card).getByRole('heading', { name: 'Work mode' })).toBeInTheDocument()
        expect(card).toHaveTextContent(
          'Turns on optional Portfolio, Executive Summary, Slack, Jira, and Confluence pages, dashboard widgets, and background sync. Turning Work mode off pauses sync and hides work views while preserving your saved connections and setup.'
        )
        expect(card).not.toHaveTextContent(/Restart the backend/i)
        expect(card).not.toHaveTextContent(/Admin/i)
        expect(screen.queryByTestId('work-mode-ai-disclosure')).not.toBeInTheDocument()

        const toggle = screen.getByTestId('enterprise-extension-toggle')
        expect(toggle).toHaveAttribute('aria-label', 'Work mode')
        expect(toggle).toHaveAttribute('aria-checked', 'false')

        mockedApiGet.mockClear()
        fireEvent.click(toggle)

        // Optimistically flipped, disabled while PATCH is in flight, and zero premature Work status probes
        expect(useAppStore.getState().enterpriseEnabled).toBe(true)
        expect(toggle).toBeDisabled()
        expect(mockedApiPatch).toHaveBeenCalledWith('/settings', { enterprise_enabled: true })
        expect(mockedApiGet.mock.calls.some(([u]) => u === '/slack/status' || u === '/atlassian/status')).toBe(false)

        await act(async () => {
          resolvePatch({})
        })

        await waitFor(() => {
          expect(toggle).not.toBeDisabled()
          expect(mockedApiGet).toHaveBeenCalledWith('/slack/status')
          expect(mockedApiGet).toHaveBeenCalledWith('/atlassian/status')
          expect(within(card).getByText('Slack: Connected')).toBeInTheDocument()
          expect(within(card).getByText('Jira & Confluence: Connected')).toBeInTheDocument()
          expect(within(card).getByText('Portfolio & Executive Summary: Enabled')).toBeInTheDocument()
        })

        const disclosure = screen.getByTestId('work-mode-ai-disclosure')
        expect(disclosure).toHaveTextContent(
          "Work data stays on your computer until you ask AI to summarize, chat about, or draft a reply to an item. Selected content is then sent to the AI provider you choose under that account's terms. Make sure your workplace policies allow using your connected AI accounts with work content."
        )
      } finally {
        mockedApiGet.mockResolvedValue({})
        mockedApiPatch.mockResolvedValue({})
      }
    })

    it('rolls back Work mode toggle in Settings and surfaces a toast when PATCH rejects', async () => {
      mockAddPersistentToast.mockReset()
      mockedApiPatch.mockRejectedValueOnce(new Error('save failed'))

      try {
        renderSettings()
        fireEvent.click(screen.getByRole('button', { name: 'AI behavior' }))

        const toggle = screen.getByTestId('enterprise-extension-toggle')
        fireEvent.click(toggle)

        await waitFor(() => {
          expect(useAppStore.getState().enterpriseEnabled).toBe(false)
          expect(toggle).toHaveAttribute('aria-checked', 'false')
          expect(toggle).not.toBeDisabled()
        })
        expect(mockAddPersistentToast).toHaveBeenCalledWith(
          expect.objectContaining({ title: "Couldn't save" })
        )
      } finally {
        mockedApiPatch.mockResolvedValue({})
      }
    })

    it('keeps Gemini tab labeled Gemini even when Work mode is enabled and makes Sync help keyboard and tap accessible', () => {
      useAppStore.setState({ enterpriseEnabled: true, enterpriseRuntimeReady: true })
      renderSettings()

      const geminiTab = screen.getByTestId('provider-tab-gemini')
      expect(geminiTab).toHaveTextContent('Gemini')
      expect(geminiTab).not.toHaveTextContent('Gemini Enterprise')

      const syncHelpBtn = screen.getByRole('button', { name: 'About settings sync' })
      expect(syncHelpBtn).toHaveAttribute('type', 'button')
      expect(syncHelpBtn).toHaveAttribute('aria-expanded', 'false')

      fireEvent.click(syncHelpBtn)
      expect(syncHelpBtn).toHaveAttribute('aria-expanded', 'true')
      expect(
        screen.getByText('Keep your settings the same across all your devices using a private git repo you own.')
      ).toBeInTheDocument()

      fireEvent.keyDown(document, { key: 'Escape' })
      expect(syncHelpBtn).toHaveAttribute('aria-expanded', 'false')
    })

    it('renders GitHub connect section in Connections tab', async () => {
      renderSettings()
      const githubPill = screen.getByTestId('pill-github')
      fireEvent.click(githubPill)
      expect(screen.getByTestId('github-connect-section')).toBeInTheDocument()
    })

    it('renders Atlassian connect section in Connections tab when enterpriseEnabled is true', async () => {
      useAppStore.setState({ enterpriseEnabled: true, enterpriseRuntimeReady: true })
      renderSettings()
      const atlassianPill = screen.getByTestId('pill-atlassian')
      fireEvent.click(atlassianPill)
      expect(screen.getByTestId('atlassian-connect-section')).toBeInTheDocument()
    })

    it('renders GithubSetupCard inside github section after api resolves', async () => {
      renderSettings()
      const githubPill = screen.getByTestId('pill-github')
      fireEvent.click(githubPill)
      const card = await screen.findByTestId('onboarding-github-card')
      expect(card).toBeInTheDocument()
    })

    it('renders an always-available Atlassian connect path after api resolves when enterpriseEnabled is true', async () => {
      useAppStore.setState({ enterpriseEnabled: true, enterpriseRuntimeReady: true })
      renderSettings()
      const atlassianPill = screen.getByTestId('pill-atlassian')
      fireEvent.click(atlassianPill)
      const card = await screen.findByTestId('atlassian-connect-disconnected')
      expect(card).toBeInTheDocument()
    })
  })

  describe('Data Management and Shared Links tab scoping', () => {
    it('Data Management and Shared links sections are not shown (removed)', () => {
      renderSettings()
      expect(screen.queryByRole('heading', { name: 'Data Management' })).not.toBeInTheDocument()
      expect(screen.queryByRole('heading', { name: 'Shared links' })).not.toBeInTheDocument()
    })
  })

  describe('Tab order', () => {
    it('Developer tab no longer exists in nav', () => {
      renderSettings()
      expect(screen.queryByRole('button', { name: 'Developer' })).not.toBeInTheDocument()
    })

    it('AI & Chat tab no longer exists in nav', () => {
      renderSettings()
      expect(screen.queryByRole('button', { name: 'AI & Chat' })).not.toBeInTheDocument()
    })
  })

  describe('AI Accounts unified card and Connections sections', () => {
    it('renders all 3 distinct Connections sections and the unified 3-tab AI Accounts card without redundant default-provider tiles', () => {
      renderSettings()
      expect(screen.getByTestId('settings-section-ai-accounts')).toBeInTheDocument()
      expect(screen.getByTestId('settings-section-import-tools')).toBeInTheDocument()
      expect(screen.getByTestId('settings-section-connected-apps')).toBeInTheDocument()

      const aiAccountsCard = screen.getByTestId('ai-accounts-card')
      expect(aiAccountsCard).toBeInTheDocument()
      expect(within(aiAccountsCard).getByRole('heading', { name: 'AI Accounts' })).toBeInTheDocument()
      expect(screen.getByTestId('provider-tab-anthropic')).toHaveAttribute('aria-pressed', 'true')
      expect(screen.getByTestId('provider-tab-gemini')).toHaveAttribute('aria-pressed', 'false')
      expect(screen.getByTestId('provider-tab-codex')).toHaveAttribute('aria-pressed', 'false')
      expect(screen.queryByTestId('provider-card-claude')).not.toBeInTheDocument()
      expect(screen.queryByTestId('provider-card-gemini')).not.toBeInTheDocument()
    })

    it('switches cleanly across Claude, Gemini, and Codex tabs inside AI Accounts', async () => {
      vi.mocked(api.get).mockImplementation((path: string) => {
        if (path === '/chatgpt/status') return Promise.resolve({ state: 'ready', email: 'me@example.com' })
        return Promise.resolve({})
      })
      renderSettings()

      // Default tab is Claude
      expect(screen.getByTestId('claude-code-ready-indicator')).toBeInTheDocument()
      expect(screen.getByTestId('chat-backend-radios')).toBeInTheDocument()
      expect(screen.getByTestId('anthropic-model-dropdown')).toBeInTheDocument()

      // Switch to Gemini tab
      fireEvent.click(screen.getByTestId('provider-tab-gemini'))
      expect(screen.getByTestId('provider-tab-gemini')).toHaveAttribute('aria-pressed', 'true')
      expect(screen.getByTestId('gemini-plan-status')).toBeInTheDocument()
      expect(screen.getByTestId('gemini-model-dropdown')).toBeInTheDocument()
      expect(screen.queryByTestId('anthropic-model-dropdown')).not.toBeInTheDocument()

      // Switch to Codex tab
      fireEvent.click(screen.getByTestId('provider-tab-codex'))
      expect(screen.getByTestId('provider-tab-codex')).toHaveAttribute('aria-pressed', 'true')
      expect(screen.getByTestId('codex-account-panel')).toBeInTheDocument()
      await waitFor(() => {
        expect(screen.getByTestId('chatgpt-plan-card')).toHaveTextContent('Connected as me@example.com')
      })

      // Switch back to Claude tab
      fireEvent.click(screen.getByTestId('provider-tab-anthropic'))
      expect(screen.getByTestId('provider-tab-anthropic')).toHaveAttribute('aria-pressed', 'true')
      expect(screen.getByTestId('anthropic-model-dropdown')).toBeInTheDocument()
    })

    it('shows api_error text on the Gemini tab when gemini status returns api_reachable=false with an error', async () => {
      vi.mocked(api.get).mockImplementation((path: string) => {
        if (path === '/gemini/status')
          return Promise.resolve({ available: false, email: null, api_error: 'serviceusage.services.use permission denied' })
        return Promise.resolve({})
      })
      renderSettings()
      fireEvent.click(screen.getByTestId('provider-tab-gemini'))
      await waitFor(() => {
        expect(screen.getByTestId('gemini-api-error')).toBeInTheDocument()
      })
      expect(screen.getByTestId('gemini-api-error')).toHaveTextContent('permission denied')
    })

    it('does not show api_error element on the Gemini tab when gemini is available', async () => {
      vi.mocked(api.get).mockImplementation((path: string) => {
        if (path === '/gemini/status')
          return Promise.resolve({ available: true, email: 'user@example.com', api_error: null })
        return Promise.resolve({})
      })
      renderSettings()
      fireEvent.click(screen.getByTestId('provider-tab-gemini'))
      await waitFor(() => {
        expect(screen.getByText('user@example.com')).toBeInTheDocument()
      })
      expect(screen.queryByTestId('gemini-api-error')).not.toBeInTheDocument()
    })

    it('loads default_model from API on mount and updates the store', async () => {
      const mockedApiGet = vi.mocked(api.get)
      mockedApiGet.mockImplementation((path: string) =>
        path === '/settings' ? Promise.resolve({ default_model: '@gemini' }) : Promise.resolve({})
      )

      renderSettings()

      await waitFor(() => {
        expect(useAppStore.getState().defaultChatModel).toBe('gemini')
      })
      mockedApiGet.mockResolvedValue({})
    })

    it('falls back to provider field when default_model is not set', async () => {
      const mockedApiGet = vi.mocked(api.get)
      mockedApiGet.mockImplementation((path: string) =>
        path === '/settings' ? Promise.resolve({ provider: 'Google Gemini' }) : Promise.resolve({})
      )

      renderSettings()

      await waitFor(() => {
        expect(useAppStore.getState().defaultChatModel).toBe('gemini')
      })
      mockedApiGet.mockResolvedValue({})
    })
  })

  describe('Anthropic model dropdown', () => {
    it('model dropdown shows when anthropic backend selected', async () => {
      // Default provider is Anthropic. The dropdown should render.
      renderSettings()
      await waitFor(() => {
        expect(screen.getByTestId('anthropic-model-dropdown')).toBeInTheDocument()
      })
    })

    it('model dropdown hides when gemini backend selected', async () => {
      renderSettings()
      // Dropdown is present by default
      await waitFor(() => {
        expect(screen.getByTestId('anthropic-model-dropdown')).toBeInTheDocument()
      })
      // Switch to Gemini tab
      fireEvent.click(screen.getByTestId('provider-tab-gemini'))
      await waitFor(() => {
        expect(screen.queryByTestId('anthropic-model-dropdown')).not.toBeInTheDocument()
      })
      expect(screen.getByTestId('gemini-model-dropdown')).toBeInTheDocument()
    })

    it('shows current Claude models (Opus 5.5, Fable 5.2, Sonnet 5.5, Haiku 5.5)', async () => {
      renderSettings()
      const dropdown = await screen.findByTestId('anthropic-model-dropdown')
      const options = dropdown.querySelectorAll('option')
      const labels = Array.from(options).map((o) => o.textContent?.trim())
      // Labels should be plain-language, not raw ids.
      expect(labels).toContain('Opus 5.5')
      expect(labels).toContain('Fable 5.2')
      expect(labels).toContain('Sonnet 5.5')
      expect(labels).toContain('Haiku 5.5')
      expect(labels).toContain('Opus 4.6')
      expect(labels).toContain('Sonnet 4.6')
      expect(labels).toContain('Haiku 4.5')
      // Old ids must not leak into the UI.
      expect(labels).not.toContain('claude-opus-4-20250514')
      expect(labels).not.toContain('claude-sonnet-4-20250514')
      expect(labels).not.toContain('claude-haiku-35-20241022')
    })
  })

  describe('Feature toggle key normalization', () => {
    it('reads lowercase feature keys from backend and applies them correctly', async () => {
      // Simulate a backend that returns lowercase keys (old format)
      const mockedApiGet = vi.mocked(api.get)
      mockedApiGet.mockResolvedValue({
        features: { tasks: false, chat: true, activity: true },
      })

      renderSettings()

      await waitFor(() => {
        const state = useAppStore.getState()
        const tasks = state.features.find((f) => f.label === 'Tasks')
        expect(tasks?.enabled).toBe(false)
      })

      const state = useAppStore.getState()
      const chat = state.features.find((f) => f.label === 'Chat')
      expect(chat?.enabled).toBe(true)
      const activity = state.features.find((f) => f.label === 'Activity')
      expect(activity?.enabled).toBe(true)
    })

    it('reads TitleCase feature keys from backend and applies them correctly', async () => {
      const mockedApiGet = vi.mocked(api.get)
      mockedApiGet.mockResolvedValue({
        features: { Tasks: false, Chat: true, Activity: true },
      })

      renderSettings()

      await waitFor(() => {
        const state = useAppStore.getState()
        const tasks = state.features.find((f) => f.label === 'Tasks')
        expect(tasks?.enabled).toBe(false)
      })

      const state = useAppStore.getState()
      const chat = state.features.find((f) => f.label === 'Chat')
      expect(chat?.enabled).toBe(true)
    })

    it('falls back to store defaults when feature key is missing from backend', async () => {
      const mockedApiGet = vi.mocked(api.get)
      // Only send some keys, not all
      mockedApiGet.mockResolvedValue({
        features: { tasks: false },
      })

      renderSettings()

      await waitFor(() => {
        const state = useAppStore.getState()
        const tasks = state.features.find((f) => f.label === 'Tasks')
        expect(tasks?.enabled).toBe(false)
      })

      // Chat was not in the API response, so it should keep its default (true)
      const state = useAppStore.getState()
      const chat = state.features.find((f) => f.label === 'Chat')
      expect(chat?.enabled).toBe(true)
    })
  })

  describe('MCP servers panel moved to Agents tab', () => {
    it('does not show Connected Tools in Settings', async () => {
      renderSettings()

      await waitFor(() => {
        expect(screen.queryByText('Connected Tools')).not.toBeInTheDocument()
      })
    })

    it('does not show MCP servers section heading in Settings', async () => {
      renderSettings()

      await waitFor(() => {
        expect(screen.queryByText('MCP servers')).not.toBeInTheDocument()
      })
    })

    it('does not show ostk-managed server content in Settings', async () => {
      const mockedApiGet = vi.mocked(api.get)
      mockedApiGet.mockImplementation((path: string) => {
        if (path === '/secrets/key-status') {
          return Promise.resolve({ google_oauth_available: false })
        }
        return Promise.resolve({})
      })

      renderSettings()

      await waitFor(() => {
        expect(screen.queryByText('Managed automatically (configured in your profile)')).not.toBeInTheDocument()
      })
    })
  })

  describe('Connections section', () => {
    it('fires all four connection status fetches in parallel, not serially', async () => {
      // Track call ordering. If the code awaits each request before
      // starting the next, we would see call 2 start only after call 1
      // resolves. Parallel dispatch means all four names appear before
      // any of the deferred promises have resolved.
      const dispatched: string[] = []
      const resolvers: Record<string, () => void> = {}

      vi.mocked(api.get).mockImplementation((path: string) => {
        dispatched.push(path)
        // Keys we care about get a deferred response so the test can
        // observe that all four were dispatched before any resolved.
        const connectionPaths = [
          '/gmail/auth/status',
          '/calendar/auth/status',
          '/drive/auth/status',
          '/slack/status',
        ]
        if (connectionPaths.includes(path)) {
          return new Promise((resolve) => {
            resolvers[path] = () => {
              if (path === '/slack/status') {
                resolve({ connected: true, team_name: 'Acme' })
              } else {
                resolve({ authenticated: true, email: 'test@example.com' })
              }
            }
          })
        }
        return Promise.resolve({})
      })

      useAppStore.setState({ enterpriseEnabled: true, enterpriseRuntimeReady: true })
      renderSettings()

      // Wait for all four to have been dispatched. If the code awaited
      // each response in sequence, this would time out because later
      // paths would never be dispatched until earlier ones resolved.
      await waitFor(() => {
        expect(dispatched).toContain('/gmail/auth/status')
        expect(dispatched).toContain('/calendar/auth/status')
        expect(dispatched).toContain('/drive/auth/status')
        expect(dispatched).toContain('/slack/status')
      })

      // Now resolve all four and confirm the pills render with connected status.
      resolvers['/gmail/auth/status']()
      resolvers['/calendar/auth/status']()
      resolvers['/drive/auth/status']()
      resolvers['/slack/status']()

      await waitFor(() => {
        expect(screen.getByTestId('pill-google')).toBeInTheDocument()
        expect(screen.getByTestId('pill-slack')).toBeInTheDocument()
      })
    })

    it('renders the four active connection pills when enterpriseEnabled is true: Google, Slack, GitHub, Atlassian', async () => {
      useAppStore.setState({ enterpriseEnabled: true, enterpriseRuntimeReady: true })
      renderSettings()

      await waitFor(() => {
        expect(screen.getByTestId('pill-google')).toBeInTheDocument()
        expect(screen.getByTestId('pill-slack')).toBeInTheDocument()
        expect(screen.getByTestId('pill-github')).toBeInTheDocument()
        expect(screen.getByTestId('pill-atlassian')).toBeInTheDocument()
      })
    })

    it('the texting-from-phone surfaces are fully removed (→2970)', async () => {
      renderSettings()

      await waitFor(() => {
        expect(screen.getByTestId('pill-google')).toBeInTheDocument()
      })
      expect(screen.queryByTestId('pill-text-youros')).not.toBeInTheDocument()
      expect(screen.queryByTestId('pill-imessage')).not.toBeInTheDocument()
      expect(screen.queryByTestId('text-youros-section')).not.toBeInTheDocument()
      expect(screen.queryByTestId('text-bridge-section')).not.toBeInTheDocument()
      expect(screen.queryByTestId('channel-routing-rules-section')).not.toBeInTheDocument()
      expect(screen.queryByTestId('inbound-imessage-toggle')).not.toBeInTheDocument()
    })

    it('expands Google pill details when clicked', async () => {
      renderSettings()

      const googlePill = screen.getByTestId('pill-google')
      fireEvent.click(googlePill)

      await waitFor(() => {
        expect(screen.getByTestId('google-connect-section')).toBeVisible()
      })
    })

    it('collapses Google pill when clicked again', async () => {
      renderSettings()

      const googlePill = screen.getByTestId('pill-google')
      fireEvent.click(googlePill)

      await waitFor(() => {
        expect(screen.getByTestId('google-connect-section')).toBeVisible()
      })

      fireEvent.click(googlePill)

      await waitFor(() => {
        expect(screen.queryByTestId('google-connect-section')).not.toBeInTheDocument()
      })
    })

    it('shows connected status for Gmail when authenticated', async () => {
      vi.mocked(api.get).mockImplementation((path: string) => {
        if (path === '/drive/auth/status') return Promise.resolve({ authenticated: true, email: 'test@example.com' })
        if (path === '/gmail/auth/status') return Promise.resolve({ authenticated: true, email: null })
        if (path === '/calendar/auth/status') return Promise.resolve({ authenticated: true, email: null })
        if (path === '/slack/status') return Promise.resolve({ connected: false, team_name: '' })
        return Promise.resolve({})
      })

      renderSettings()

      await waitFor(() => {
        const googlePill = screen.getByTestId('pill-google')
        expect(googlePill.textContent).toContain('test@example.com')
      })
    })

    it('shows disconnected subtitle when services are not connected', async () => {
      vi.mocked(api.get).mockImplementation((path: string) => {
        if (path === '/gmail/auth/status') return Promise.resolve({ authenticated: false, email: null })
        if (path === '/calendar/auth/status') return Promise.resolve({ authenticated: false, email: null })
        if (path === '/drive/auth/status') return Promise.resolve({ authenticated: false, email: null })
        if (path === '/slack/status') return Promise.resolve({ connected: false, team_name: '' })
        return Promise.resolve({})
      })

      renderSettings()

      await waitFor(() => {
        const googlePill = screen.getByTestId('pill-google')
        expect(googlePill.textContent).toContain('Sign in to use Gmail, Calendar, and Drive')
      })
    })

    it('clicking Disconnect button calls /drive/auth/revoke and updates UI', async () => {
      vi.mocked(api.get).mockImplementation((path: string) => {
        if (path === '/drive/auth/status') return Promise.resolve({ authenticated: true, email: 'test@example.com' })
        if (path === '/gmail/auth/status') return Promise.resolve({ authenticated: true, email: null })
        if (path === '/calendar/auth/status') return Promise.resolve({ authenticated: true, email: null })
        if (path === '/slack/status') return Promise.resolve({ connected: false, team_name: '' })
        return Promise.resolve({})
      })
      vi.mocked(api.post).mockResolvedValue({})

      renderSettings()

      // Expand the Google pill
      const googlePill = screen.getByTestId('pill-google')
      fireEvent.click(googlePill)

      // Wait for the expand and find the Disconnect button
      await waitFor(() => {
        const googleCard = screen.getByTestId('google-connect-section')
        expect(googleCard).toBeInTheDocument()
      })

      // Click Disconnect
      const disconnectBtn = screen.getByRole('button', { name: /Disconnect/i })
      fireEvent.click(disconnectBtn)

      // Verify the API was called with the correct endpoint
      await waitFor(() => {
        expect(vi.mocked(api.post)).toHaveBeenCalledWith('/drive/auth/revoke', {})
      })

      // Verify UI shows disconnected state
      await waitFor(() => {
        const googlePill = screen.getByTestId('pill-google')
        expect(googlePill.textContent).toContain('Sign in to use Gmail, Calendar, and Drive')
      })
    })

    // The →1695 iMessage status-dot tests lived here. The texting-from-phone
    // pills were removed for good in →2970; the removal is pinned by the
    // "texting-from-phone surfaces are fully removed" test above.
  })

  describe('Chat backend section (unified inside AI Accounts Claude tab)', () => {
    it('renders Claude sign-in preference inside the unified AI Accounts card', () => {
      renderSettings()
      const aiAccountsCard = screen.getByTestId('ai-accounts-card')
      expect(within(aiAccountsCard).getByTestId('chat-backend-section')).toBeInTheDocument()
      expect(within(aiAccountsCard).getByText('Claude sign-in preference')).toBeInTheDocument()
    })

    it('AI Accounts card has a single top-level AI Accounts heading', () => {
      renderSettings()
      const aiAccountsCard = screen.getByTestId('ai-accounts-card')
      expect(aiAccountsCard).toBeInTheDocument()
      expect(aiAccountsCard.querySelector('h2')?.textContent).toBe('AI Accounts')
    })

    it('renders all 3 Claude sign-in preference radios inside the chat-backend-section', () => {
      renderSettings()
      const chatBackendSection = screen.getByTestId('chat-backend-section')
      const radios = chatBackendSection.querySelectorAll('input[type="radio"]')
      expect(radios.length).toBe(3)
    })

    it('toggling provider tab does NOT call chat_backend_preference API', () => {
      renderSettings()
      fireEvent.click(screen.getByTestId('provider-tab-gemini'))
      const patchCalls = vi.mocked(api.patch).mock.calls
      const chatBackendCalls = patchCalls.filter(
        ([, body]) => body && typeof body === 'object' && 'chat_backend_preference' in body
      )
      expect(chatBackendCalls).toHaveLength(0)
    })

    it('renders the Re-check button', () => {
      renderSettings()
      expect(screen.getByTestId('claude-recheck-button')).toBeInTheDocument()
    })

    it('Re-check button calls the chat-backend-status endpoint', async () => {
      vi.mocked(api.get).mockResolvedValue({})
      renderSettings()
      fireEvent.click(screen.getByTestId('claude-recheck-button'))
      await waitFor(() => {
        expect(vi.mocked(api.get)).toHaveBeenCalledWith('/settings/chat-backend-status')
      })
    })
  })

  describe('Provider sign-in status (Fix 1)', () => {
    it('renders the claude-code-ready-indicator in the chat-backend-section', () => {
      renderSettings()
      const chatBackendSection = screen.getByTestId('chat-backend-section')
      expect(chatBackendSection.querySelector('[data-testid="claude-code-ready-indicator"]')).toBeInTheDocument()
    })

    it('shows sign-in instructions when Claude is not signed in', async () => {
      vi.mocked(api.get).mockImplementation((path: string) => {
        if (path === '/settings/chat-backend-status') return Promise.resolve({ claude_code_available: false })
        return Promise.resolve({})
      })
      renderSettings()
      await waitFor(() => {
        expect(screen.getByTestId('claude-login-instructions')).toBeInTheDocument()
      })
      expect(screen.getByText(/open a terminal \(terminal or powershell\)/i)).toBeInTheDocument()
    })

    it('does not show sign-in instructions when Claude is signed in', async () => {
      vi.mocked(api.get).mockImplementation((path: string) => {
        if (path === '/settings/chat-backend-status') return Promise.resolve({ claude_code_available: true })
        return Promise.resolve({})
      })
      renderSettings()
      await waitFor(() => {
        expect(screen.getByTestId('claude-auth-status-signed-in')).toBeInTheDocument()
      })
      expect(screen.queryByTestId('claude-login-instructions')).not.toBeInTheDocument()
    })
  })
})

describe('Settings - Enter key submit', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useUpgradeStatusStore.getState().reset()
    exitDemoMode()
    vi.mocked(api.get).mockResolvedValue({})
    useAppStore.setState({ osName: 'yourOS', darkMode: false })
  })

  it('Enter on the OS Identifier field saves the name', async () => {
    renderSettings()

    // OS Identifier field lives in the Appearance section (always rendered in new layout)
    await waitFor(() => {
      expect(screen.getAllByText('Appearance').length).toBeGreaterThan(0)
    })

    const osInput = await screen.findByDisplayValue('yourOS')
    fireEvent.change(osInput, { target: { value: 'CustomOS' } })
    fireEvent.keyDown(osInput, { key: 'Enter' })

    // handleOsNameBlur sets store and patches settings
    await waitFor(() => {
      expect(useAppStore.getState().osName).toBe('CustomOS')
    })
  })

  it('MCP server add form is not present in Settings (moved to Agents)', async () => {
    renderSettings()

    await waitFor(() => {
      expect(screen.queryByPlaceholderText('Server name (e.g. Stitch)')).not.toBeInTheDocument()
      expect(screen.queryByPlaceholderText('Paste your server URL after running setup')).not.toBeInTheDocument()
    })
  })

  describe('Compression toggle', () => {
    it('does not render a Compression toggle in Settings', () => {
      renderSettings()
      expect(screen.queryByTestId('compression-toggle')).not.toBeInTheDocument()
      expect(screen.queryByText('Compression')).not.toBeInTheDocument()
    })
  })

  describe('Standing instructions', () => {
    it('renders the unified AI Instructions card combining Standing instructions and Saved memory', () => {
      renderSettings()
      const section = screen.getByTestId('standing-instructions-section')
      expect(section).toBeInTheDocument()
      expect(within(section).getByRole('heading', { name: 'AI Instructions' })).toBeInTheDocument()
      expect(screen.queryByRole('heading', { name: 'AI behavior' })).not.toBeInTheDocument()
      expect(screen.queryByRole('heading', { name: 'Memory' })).not.toBeInTheDocument()
      expect(within(section).getByTestId('standing-instructions-textarea')).toBeInTheDocument()
      expect(within(section).getByTestId('standing-instructions-save')).toBeInTheDocument()
      expect(within(section).getByTestId('settings-rules-link')).toBeInTheDocument()
      expect(within(section).getByTestId('memory-editor')).toBeInTheDocument()
      expect(within(section).getByTestId('memory-save-button')).toBeInTheDocument()
      expect(within(section).getByTestId('chat-memory-toggle')).toBeInTheDocument()
      expect(section.querySelector('#memory')).not.toBeNull()
    })

    it('uses the standing-instructions id so the Usage page link can deep-link to it', () => {
      renderSettings()
      const section = screen.getByTestId('standing-instructions-section')
      expect(section.id).toBe('standing-instructions')
    })

    it('opens the Preferences tab so standing-instructions is visible when URL hash is #standing-instructions', () => {
      const previousHash = window.location.hash
      window.location.hash = '#standing-instructions'
      try {
        renderSettings()
        const section = screen.getByTestId('standing-instructions-section')
        let node: HTMLElement | null = section
        while (node) {
          expect(node.className).not.toContain('hidden')
          node = node.parentElement
        }
      } finally {
        window.location.hash = previousHash
      }
    })

    it('saves standing_instructions via PATCH when the Save button is clicked', async () => {
      renderSettings()
      const textarea = screen.getByTestId('standing-instructions-textarea') as HTMLTextAreaElement
      fireEvent.change(textarea, { target: { value: 'Always reply in plain language.' } })
      fireEvent.click(screen.getByTestId('standing-instructions-save'))
      await waitFor(() => {
        expect(mockedApiPatch).toHaveBeenCalledWith(
          '/settings',
          expect.objectContaining({ standing_instructions: 'Always reply in plain language.' }),
        )
      })
    })

    it('loads the saved standing_instructions from the server on mount', async () => {
      vi.mocked(api.get).mockImplementation((url: string) => {
        if (url === '/settings') {
          return Promise.resolve({ standing_instructions: 'Keep replies short.' })
        }
        return Promise.resolve({})
      })
      renderSettings()
      await waitFor(() => {
        const textarea = screen.getByTestId('standing-instructions-textarea') as HTMLTextAreaElement
        expect(textarea.value).toBe('Keep replies short.')
      })
    })

    it('test_standing_instructions_hydrates_from_server_on_mount', async () => {
      // The textarea must be populated from GET /api/settings on first render
      // so the user sees their existing instructions. The bug report was that
      // this did not happen and the user's stored value looked lost.
      vi.mocked(api.get).mockImplementation((url: string) => {
        if (url === '/settings') {
          return Promise.resolve({
            standing_instructions: 'be nice to me and be the best you can be but always be accurate',
          })
        }
        return Promise.resolve({})
      })
      renderSettings()
      await waitFor(() => {
        const textarea = screen.getByTestId('standing-instructions-textarea') as HTMLTextAreaElement
        expect(textarea.value).toBe('be nice to me and be the best you can be but always be accurate')
      })
    })

    it('test_standing_instructions_save_patches_and_shows_toast', async () => {
      // Clicking Save must both PATCH /api/settings and surface a visible
      // confirmation so the user knows the write succeeded. Actionable
      // feedback is required per the project rule.
      mockedApiPatch.mockResolvedValueOnce({})
      renderSettings()
      const textarea = screen.getByTestId('standing-instructions-textarea') as HTMLTextAreaElement
      fireEvent.change(textarea, { target: { value: 'Keep replies short.' } })
      fireEvent.click(screen.getByTestId('standing-instructions-save'))
      await waitFor(() => {
        expect(mockedApiPatch).toHaveBeenCalledWith(
          '/settings',
          expect.objectContaining({ standing_instructions: 'Keep replies short.' }),
        )
      })
      await waitFor(() => {
        const status = screen.getByTestId('standing-instructions-status')
        expect(status).toHaveTextContent('Saved')
      })
    })

    it('test_standing_instructions_save_failure_shows_error', async () => {
      // If the PATCH fails the user must see an actionable error message,
      // not a silent Save. The error span must be role=alert so screen
      // readers announce it.
      mockedApiPatch.mockRejectedValueOnce(new Error('network down'))
      renderSettings()
      const textarea = screen.getByTestId('standing-instructions-textarea') as HTMLTextAreaElement
      fireEvent.change(textarea, { target: { value: 'anything' } })
      fireEvent.click(screen.getByTestId('standing-instructions-save'))
      await waitFor(() => {
        const status = screen.getByTestId('standing-instructions-status')
        expect(status).toHaveTextContent(/could not save/i)
        expect(status).toHaveAttribute('role', 'alert')
      })
    })

    it('renders the Suggest for me button above the textarea', () => {
      renderSettings()
      expect(screen.getByTestId('standing-instructions-suggest')).toBeInTheDocument()
      expect(screen.getByTestId('standing-instructions-suggest')).toHaveTextContent(/suggest for me/i)
    })

    it('clicking Suggest for me calls the suggest endpoint and renders checkboxes', async () => {
      vi.mocked(api.post).mockImplementation((url: string) => {
        if (url === '/settings/standing-instructions/suggest') {
          return Promise.resolve({
            suggestions: [
              'Always explain things in plain language.',
              'Prefer Google Calendar for scheduling.',
              'Never use em-dashes.',
            ],
          })
        }
        return Promise.resolve({})
      })
      renderSettings()
      fireEvent.click(screen.getByTestId('standing-instructions-suggest'))
      await waitFor(() => {
        expect(vi.mocked(api.post)).toHaveBeenCalledWith(
          '/settings/standing-instructions/suggest',
          expect.anything(),
        )
      })
      await waitFor(() => {
        expect(screen.getByTestId('standing-instructions-suggestions')).toBeInTheDocument()
      })
      // Three suggestions must each have a checkbox and text input.
      expect(screen.getByTestId('standing-instructions-suggestion-check-0')).toBeInTheDocument()
      expect(screen.getByTestId('standing-instructions-suggestion-check-1')).toBeInTheDocument()
      expect(screen.getByTestId('standing-instructions-suggestion-check-2')).toBeInTheDocument()
      const row0 = screen.getByTestId('standing-instructions-suggestion-text-0') as HTMLInputElement
      expect(row0.value).toBe('Always explain things in plain language.')
      // All checked by default so "Save all checked" is the happy path.
      const check0 = screen.getByTestId('standing-instructions-suggestion-check-0') as HTMLInputElement
      expect(check0.checked).toBe(true)
    })

    it('Save all checked joins checked rows with newlines and PATCHes the store', async () => {
      vi.mocked(api.post).mockResolvedValueOnce({
        suggestions: [
          'Always explain things in plain language.',
          'Prefer Google Calendar for scheduling.',
          'Never use em-dashes.',
        ],
      })
      mockedApiPatch.mockResolvedValueOnce({})
      renderSettings()
      fireEvent.click(screen.getByTestId('standing-instructions-suggest'))
      await waitFor(() => {
        expect(screen.getByTestId('standing-instructions-suggestions')).toBeInTheDocument()
      })
      // Uncheck the middle one so only rows 0 and 2 are saved.
      fireEvent.click(screen.getByTestId('standing-instructions-suggestion-check-1'))
      fireEvent.click(screen.getByTestId('standing-instructions-save-checked'))
      await waitFor(() => {
        expect(mockedApiPatch).toHaveBeenCalledWith(
          '/settings',
          expect.objectContaining({
            standing_instructions: 'Always explain things in plain language.\nNever use em-dashes.',
          }),
        )
      })
    })

    it('Save all checked appends to existing instructions instead of replacing', async () => {
      vi.mocked(api.get).mockImplementation((url: string) => {
        if (url === '/settings') {
          return Promise.resolve({ standing_instructions: 'Keep replies short.' })
        }
        return Promise.resolve({})
      })
      vi.mocked(api.post).mockResolvedValueOnce({
        suggestions: ['Prefer Gmail for email drafts.'],
      })
      mockedApiPatch.mockResolvedValueOnce({})
      renderSettings()
      // Wait for the existing instructions to hydrate.
      await waitFor(() => {
        const ta = screen.getByTestId('standing-instructions-textarea') as HTMLTextAreaElement
        expect(ta.value).toBe('Keep replies short.')
      })
      fireEvent.click(screen.getByTestId('standing-instructions-suggest'))
      await waitFor(() => {
        expect(screen.getByTestId('standing-instructions-suggestions')).toBeInTheDocument()
      })
      fireEvent.click(screen.getByTestId('standing-instructions-save-checked'))
      await waitFor(() => {
        expect(mockedApiPatch).toHaveBeenCalledWith(
          '/settings',
          expect.objectContaining({
            standing_instructions: 'Keep replies short.\nPrefer Gmail for email drafts.',
          }),
        )
      })
    })

    it('Suggest failure shows an actionable error message', async () => {
      vi.mocked(api.post).mockRejectedValueOnce(new Error('network down'))
      renderSettings()
      fireEvent.click(screen.getByTestId('standing-instructions-suggest'))
      await waitFor(() => {
        const err = screen.getByTestId('standing-instructions-suggest-error')
        expect(err).toHaveTextContent(/could not get suggestions/i)
        expect(err).toHaveAttribute('role', 'alert')
      })
    })
  })
})



describe('Settings page: Developer section', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useUpgradeStatusStore.getState().reset()
    exitDemoMode()
    useAppStore.setState({
      osName: 'yourOS',
      darkMode: true,
      accentColor: 'blue',
      enterpriseEnabled: false,
      enterpriseSaving: false,
      enterpriseRuntimeReady: false,
      features: [
        { label: 'Chat', enabled: true },
        { label: 'Tasks', enabled: true },
        { label: 'Agents', enabled: true },
        { label: 'Activity', enabled: true },
        { label: 'Projects', enabled: true },
        { label: 'Specs', enabled: true },
        { label: 'Recall', enabled: true },
        { label: 'Cost Tracking', enabled: true },
      ],
    })
  })

  it('opens on AI accounts', () => {
    renderSettings()
    expect(screen.getByRole('button', { name: 'AI accounts' })).toHaveAttribute('aria-current', 'page')
  })

  it('Google card shows Connected when driveStatus.authenticated is true', async () => {
    renderSettings()
    const googlePill = screen.getByTestId('pill-google')
    fireEvent.click(googlePill)
    await waitFor(() => {
      const googleCard = screen.getByTestId('google-connect-section')
      expect(googleCard).toBeInTheDocument()
      const connectedIndicator = googleCard.querySelector('svg + p')
      if (connectedIndicator) {
        expect(connectedIndicator.textContent).toMatch(/Connected|gmail|drive/i)
      }
    })
  })
})

describe('Settings page: Push notifications toggle', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useUpgradeStatusStore.getState().reset()
    exitDemoMode()
    useAppStore.setState({
      osName: 'yourOS',
      darkMode: true,
      accentColor: 'blue',
      enterpriseEnabled: false,
      enterpriseSaving: false,
      enterpriseRuntimeReady: false,
      features: [
        { label: 'Chat', enabled: true },
        { label: 'Tasks', enabled: true },
        { label: 'Agents', enabled: true },
        { label: 'Activity', enabled: true },
        { label: 'Projects', enabled: true },
        { label: 'Specs', enabled: true },
        { label: 'Recall', enabled: true },
        { label: 'Cost Tracking', enabled: true },
      ],
    })
  })

  it('does not render push toggle when push is not supported', async () => {
    renderSettings()
    const toggle = screen.queryByTestId('push-toggle')
    expect(toggle).not.toBeInTheDocument()
  })

  it('clicking push toggle calls subscribe and turns on when subscribe succeeds', async () => {
    const { isPushSupported, subscribe, isSubscribed } = await import('../lib/pushNotifications')
    vi.mocked(isPushSupported).mockReturnValue(true)
    vi.mocked(isSubscribed).mockResolvedValue(false)
    vi.mocked(subscribe).mockResolvedValue({ ok: true })

    renderSettings()
    const toggle = await screen.findByTestId('push-toggle')

    fireEvent.click(toggle)
    await waitFor(() => {
      expect(vi.mocked(subscribe)).toHaveBeenCalled()
    })
    await waitFor(() => {
      expect(toggle).toHaveAttribute('aria-checked', 'true')
    })
    expect(screen.queryByTestId('push-help-message')).not.toBeInTheDocument()
  })

  it('keeps the toggle off and explains when the browser has notifications blocked', async () => {
    const { isPushSupported, subscribe, isSubscribed } = await import('../lib/pushNotifications')
    vi.mocked(isPushSupported).mockReturnValue(true)
    vi.mocked(isSubscribed).mockResolvedValue(false)
    vi.mocked(subscribe).mockResolvedValue({ ok: false, reason: 'blocked' })

    renderSettings()
    const toggle = await screen.findByTestId('push-toggle')

    fireEvent.click(toggle)
    const message = await screen.findByTestId('push-help-message')
    expect(message.textContent).toMatch(/turned off for this site in your browser/i)
    expect(message.textContent).toMatch(/site settings/i)
    expect(toggle).toHaveAttribute('aria-checked', 'false')
  })

  it('keeps the toggle off and explains when the server part fails', async () => {
    const { isPushSupported, subscribe, isSubscribed } = await import('../lib/pushNotifications')
    vi.mocked(isPushSupported).mockReturnValue(true)
    vi.mocked(isSubscribed).mockResolvedValue(false)
    vi.mocked(subscribe).mockResolvedValue({ ok: false, reason: 'error' })

    renderSettings()
    const toggle = await screen.findByTestId('push-toggle')

    fireEvent.click(toggle)
    const message = await screen.findByTestId('push-help-message')
    expect(message.textContent).toMatch(/couldn't turn on notifications/i)
    expect(toggle).toHaveAttribute('aria-checked', 'false')
  })

  it('explains when the permission popup was closed without an answer', async () => {
    const { isPushSupported, subscribe, isSubscribed } = await import('../lib/pushNotifications')
    vi.mocked(isPushSupported).mockReturnValue(true)
    vi.mocked(isSubscribed).mockResolvedValue(false)
    vi.mocked(subscribe).mockResolvedValue({ ok: false, reason: 'dismissed' })

    renderSettings()
    const toggle = await screen.findByTestId('push-toggle')

    fireEvent.click(toggle)
    const message = await screen.findByTestId('push-help-message')
    expect(message.textContent).toMatch(/choose allow/i)
    expect(toggle).toHaveAttribute('aria-checked', 'false')
  })

  it('clicking push toggle calls unsubscribe when subscribed', async () => {
    const { isPushSupported, unsubscribe, isSubscribed } = await import('../lib/pushNotifications')
    vi.mocked(isPushSupported).mockReturnValue(true)
    vi.mocked(isSubscribed).mockResolvedValue(true)
    vi.mocked(unsubscribe).mockResolvedValue(true)

    renderSettings()
    const toggle = await screen.findByTestId('push-toggle')
    
    fireEvent.click(toggle)
    await waitFor(() => {
      expect(vi.mocked(unsubscribe)).toHaveBeenCalled()
    })
  })

  describe('Connections skeleton loading state (→1061)', () => {
    it('shows key-status skeleton while key-status API is pending', () => {
      const mockedApiGet = vi.mocked(api.get)
      mockedApiGet.mockImplementation((path: string) => {
        if (path === '/secrets/key-status') {
          return new Promise(() => {}) // never resolves
        }
        return Promise.resolve({})
      })

      renderSettings()

      expect(screen.getByTestId('key-status-skeleton')).toBeInTheDocument()
      expect(screen.queryByText(/No key found/)).not.toBeInTheDocument()
    })

    it('hides skeleton and shows key status after API resolves with no key', async () => {
      const mockedApiGet = vi.mocked(api.get)
      mockedApiGet.mockImplementation((path: string) => {
        if (path === '/secrets/key-status') {
          return Promise.resolve({ anthropic: false, gemini: false, google_oauth_available: false })
        }
        return Promise.resolve({})
      })

      renderSettings()

      await waitFor(() => {
        expect(screen.queryByTestId('key-status-skeleton')).not.toBeInTheDocument()
      })
      expect(screen.getByText(/No key found/)).toBeInTheDocument()
    })

    it('hides skeleton and shows key available banner after API resolves with key present', async () => {
      const mockedApiGet = vi.mocked(api.get)
      mockedApiGet.mockImplementation((path: string) => {
        if (path === '/secrets/key-status') {
          return Promise.resolve({
            anthropic: true,
            anthropic_source: 'keychain',
            gemini: false,
            google_oauth_available: false,
          })
        }
        return Promise.resolve({})
      })

      renderSettings()

      await waitFor(() => {
        expect(screen.queryByTestId('key-status-skeleton')).not.toBeInTheDocument()
      })
      expect(screen.getByText(/Key available/)).toBeInTheDocument()
      expect(screen.queryByText(/No key found/)).not.toBeInTheDocument()
    })

    it('never shows amber no-key warning before key-status resolves', () => {
      const mockedApiGet = vi.mocked(api.get)
      mockedApiGet.mockImplementation((path: string) => {
        if (path === '/secrets/key-status') {
          return new Promise(() => {}) // never resolves
        }
        return Promise.resolve({})
      })

      renderSettings()

      expect(screen.queryByText(/No key found/)).not.toBeInTheDocument()
    })

    it('connection dots render immediately on mount before status loads', () => {
      const mockedApiGet = vi.mocked(api.get)
      mockedApiGet.mockImplementation((path: string) => {
        if (path === '/gmail/auth/status' || path === '/calendar/auth/status' ||
            path === '/drive/auth/status' || path === '/slack/status') {
          return new Promise(() => {}) // never resolves
        }
        return Promise.resolve({})
      })

      useAppStore.setState({ enterpriseEnabled: true, enterpriseRuntimeReady: true })
      renderSettings()

      expect(screen.getByTestId('pill-google')).toBeInTheDocument()
      expect(screen.getByTestId('pill-slack')).toBeInTheDocument()
    })
  })

  describe('Removed cards stay removed (→2970)', () => {
    function openInstructions() {
      fireEvent.click(screen.getByRole('button', { name: 'AI behavior' }))
    }

    it('the Take the tour card is gone (the tour lives in the sidebar now)', () => {
      renderSettings()
      openInstructions()
      expect(screen.queryByTestId('settings-tour-button')).not.toBeInTheDocument()
      expect(screen.queryByText('Take the tour')).not.toBeInTheDocument()
    })

    it('the Features card is gone (the sidebar handles hiding and restoring items)', () => {
      renderSettings()
      openInstructions()
      expect(screen.queryByRole('heading', { name: 'Features' })).not.toBeInTheDocument()
    })

    it('the Shortcuts card is gone', () => {
      renderSettings()
      openInstructions()
      expect(screen.queryByRole('heading', { name: 'Shortcuts' })).not.toBeInTheDocument()
      expect(screen.queryByText('Add shortcut')).not.toBeInTheDocument()
    })

    it('the Compact Mode toggle (Normal / Compact) is gone from Appearance', () => {
      renderSettings()
      openInstructions()
      expect(screen.queryByText('Compact Mode')).not.toBeInTheDocument()
      expect(screen.queryByRole('button', { name: 'Normal' })).not.toBeInTheDocument()
      expect(screen.queryByRole('button', { name: 'Compact' })).not.toBeInTheDocument()
    })

    it('Sidebar Features stays a compact 2-column list', () => {
      renderSettings()
      expect(screen.getByTestId('sidebar-features-section').innerHTML).toContain('sm:grid-cols-2')
    })
  })
})

describe('Settings: Memory provenance (F4)', () => {
  function openInstructions() {
    fireEvent.click(screen.getByRole('button', { name: 'AI behavior' }))
  }

  beforeEach(() => {
    vi.clearAllMocks()
    useUpgradeStatusStore.getState().reset()
    exitDemoMode()
    useAppStore.setState({
      osName: 'yourOS',
      darkMode: true,
      accentColor: 'blue',
      enterpriseEnabled: false,
      enterpriseSaving: false,
      enterpriseRuntimeReady: false,
      features: [
        { label: 'Chat', enabled: true },
        { label: 'Tasks', enabled: true },
        { label: 'Agents', enabled: true },
        { label: 'Activity', enabled: true },
        { label: 'Projects', enabled: true },
        { label: 'Specs', enabled: true },
        { label: 'Recall', enabled: true },
        { label: 'Cost Tracking', enabled: true },
      ],
    })
  })

  it('renders a timestamp for a bullet that has a provenance comment', async () => {
    vi.mocked(api.get).mockImplementation((path: string) => {
      if (path === '/memory') {
        return Promise.resolve({
          content: '- I prefer plain language <!-- added 2026-05-17T22:18:30Z -->',
        })
      }
      return Promise.resolve({})
    })
    render(<MemoryRouter><Settings /></MemoryRouter>)
    openInstructions()
    await waitFor(() => {
      expect(screen.getAllByTestId('memory-bullet-list')[0]).toBeInTheDocument()
    })
    expect(screen.getAllByTestId('memory-provenance-0')[0]).toHaveTextContent('added May 17, 2026')
  })

  it('renders "edited manually" for a bullet without a provenance comment', async () => {
    vi.mocked(api.get).mockImplementation((path: string) => {
      if (path === '/memory') {
        return Promise.resolve({ content: '- I like coffee' })
      }
      return Promise.resolve({})
    })
    render(<MemoryRouter><Settings /></MemoryRouter>)
    openInstructions()
    await waitFor(() => {
      expect(screen.getAllByTestId('memory-bullet-list')[0]).toBeInTheDocument()
    })
    expect(screen.getAllByTestId('memory-provenance-0')[0]).toHaveTextContent('edited manually')
  })

  it('shows overflow banner when memory is overflowed', async () => {
    vi.mocked(api.get).mockImplementation((path: string) => {
      if (path === '/memory') return Promise.resolve({ content: '- I prefer plain language' })
      if (path === '/memory/user/overflow-status') return Promise.resolve({ overflowed: true, reason: 'lines', kb: 10, lines: 155, total_kb: 10, hard_cap: false })
      return Promise.resolve({})
    })
    render(<MemoryRouter><Settings /></MemoryRouter>)
    openInstructions()
    await waitFor(() => {
      expect(screen.getByTestId('memory-overflow-banner')).toBeInTheDocument()
    })
    expect(screen.getByTestId('suggest-topics-button')).toBeInTheDocument()
  })

  it('does not show overflow banner when memory is within limits', async () => {
    vi.mocked(api.get).mockImplementation((path: string) => {
      if (path === '/memory') return Promise.resolve({ content: '- I prefer plain language' })
      if (path === '/memory/user/overflow-status') return Promise.resolve({ overflowed: false, reason: '', kb: 2, lines: 5, total_kb: 2, hard_cap: false })
      return Promise.resolve({})
    })
    render(<MemoryRouter><Settings /></MemoryRouter>)
    openInstructions()
    await waitFor(() => {
      expect(screen.queryByTestId('memory-overflow-banner')).not.toBeInTheDocument()
    })
  })

  it('shows hard-cap banner when total memory exceeds 200KB', async () => {
    vi.mocked(api.get).mockImplementation((path: string) => {
      if (path === '/memory') return Promise.resolve({ content: '- I prefer plain language' })
      if (path === '/memory/user/overflow-status') return Promise.resolve({ overflowed: true, reason: 'kb', kb: 210, lines: 500, total_kb: 210, hard_cap: true })
      return Promise.resolve({})
    })
    render(<MemoryRouter><Settings /></MemoryRouter>)
    openInstructions()
    await waitFor(() => {
      expect(screen.getAllByTestId('memory-hard-cap-banner')[0]).toBeInTheDocument()
    })
    expect(screen.queryByTestId('memory-overflow-banner')).not.toBeInTheDocument()
  })

  it('shows suggested topics after clicking Suggest topics', async () => {
    vi.mocked(api.get).mockImplementation((path: string) => {
      if (path === '/memory') return Promise.resolve({ content: "- Don't say grep.\n- Use plain language." })
      if (path === '/memory/user/overflow-status') return Promise.resolve({ overflowed: true, reason: 'lines', kb: 10, lines: 155, total_kb: 10, hard_cap: false })
      return Promise.resolve({})
    })
    vi.mocked(api.post).mockResolvedValue({ topics: [{ topic: 'writing-style', bullets: ["Don't say grep.", 'Use plain language.'] }] })
    render(<MemoryRouter><Settings /></MemoryRouter>)
    openInstructions()
    await waitFor(() => expect(screen.getByTestId('suggest-topics-button')).toBeInTheDocument())
    fireEvent.click(screen.getByTestId('suggest-topics-button'))
    await waitFor(() => expect(screen.getByTestId('suggested-topics-list')).toBeInTheDocument())
    expect(screen.getByText('writing-style')).toBeInTheDocument()
  })

  it('Gemini CLI toggle has no Experimental badge', async () => {
    vi.mocked(api.get).mockImplementation((path: string) => {
      if (path === '/settings') return Promise.resolve({ provider: 'Google Gemini' })
      return Promise.resolve({})
    })
    render(<MemoryRouter><Settings /></MemoryRouter>)
    await waitFor(() => expect(screen.getByTestId('gemini-cli-ready-indicator')).toBeInTheDocument())
    expect(screen.queryByText('Experimental')).not.toBeInTheDocument()
  })
})

describe('Settings: Gemini provider clarity', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useUpgradeStatusStore.getState().reset()
    exitDemoMode()
    useAppStore.setState({ osName: 'yourOS', darkMode: false, accentColor: 'blue', features: [] })
    vi.mocked(api.get).mockImplementation((path: string) => {
      if (path === '/settings') return Promise.resolve({ provider: 'Google Gemini' })
      if (path === '/secrets/key-status') return Promise.resolve({
        google_oauth_available: false, google_connected: false,
        anthropic: false, gemini: false, anthropic_source: 'none', gemini_source: 'none',
      })
      return Promise.resolve({})
    })
  })

  it.each([
    ['ready', 'Your Google plan is ready'],
    ['needs_sign_in', 'run agy, and sign in'],
    ['not_installed', 'Get Antigravity'],
    ['unknown', "Couldn't check"],
  ])('shows the Google plan status: %s', async (status, words) => {
    const settings = vi.mocked(api.get).getMockImplementation()!
    vi.mocked(api.get).mockImplementation((path: string) =>
      path === '/settings/chat-backend-status' ? Promise.resolve({ antigravity: status }) : settings(path))
    render(<MemoryRouter><Settings /></MemoryRouter>)
    await waitFor(() => expect(screen.getByTestId('gemini-plan-status')).toHaveTextContent(words))
  })

  it('explains that a key is separate from a Google plan', async () => {
    render(<MemoryRouter><Settings /></MemoryRouter>)
    await waitFor(() => expect(screen.getByTestId('api-key-setup-section')).toBeInTheDocument())
    expect(screen.getByTestId('api-key-setup-section')).toHaveTextContent(/API key is separate from your Google plan/i)
  })

  it('Advanced toggle exists for Gemini and Cloud instructions are hidden by default', async () => {
    render(<MemoryRouter><Settings /></MemoryRouter>)
    await waitFor(() => expect(screen.getByTestId('gemini-advanced-toggle')).toBeInTheDocument())
    expect(screen.queryByTestId('gemini-key-help')).not.toBeInTheDocument()
  })

  it('clicking the Advanced toggle reveals Cloud setup instructions', async () => {
    render(<MemoryRouter><Settings /></MemoryRouter>)
    await waitFor(() => expect(screen.getByTestId('gemini-advanced-toggle')).toBeInTheDocument())
    fireEvent.click(screen.getByTestId('gemini-advanced-toggle'))
    await waitFor(() => expect(screen.getByTestId('gemini-key-help')).toBeInTheDocument())
    expect(screen.getByTestId('gemini-key-help')).toHaveTextContent(/Google Cloud project/i)
    expect(screen.getByTestId('gemini-key-help')).toHaveTextContent(/Generative Language API/i)
  })

  it('Anthropic provider does not show the subscription note or Advanced toggle', async () => {
    vi.mocked(api.get).mockImplementation((path: string) => {
      if (path === '/settings') return Promise.resolve({ provider: 'Anthropic' })
      return Promise.resolve({})
    })
    render(<MemoryRouter><Settings /></MemoryRouter>)
    await waitFor(() => expect(screen.getByTestId('api-key-setup-section')).toBeInTheDocument())
    expect(screen.queryByTestId('gemini-advanced-toggle')).not.toBeInTheDocument()
    expect(screen.queryByText(/Gemini Advanced/i)).not.toBeInTheDocument()
  })
})

describe('Settings: Memory split suggestions (→1820)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useUpgradeStatusStore.getState().reset()
    exitDemoMode()
    vi.mocked(api.get).mockImplementation((path: string) => {
      if (path === '/memory/user/overflow-status') {
        return Promise.resolve({ overflowed: true, reason: 'lines', lines: 150, hard_cap: false })
      }
      if (path === '/memory') return Promise.resolve({ content: '- fact 1\n- fact 2' })
      return Promise.resolve({})
    })
    vi.mocked(api.post).mockImplementation((path: string) => {
      if (path === '/memory/user/suggest-topics') {
        return Promise.resolve({
          topics: [
            { topic: 'coding', bullets: ['fact 1', 'fact 2'] }
          ]
        })
      }
      return Promise.resolve({ ok: true })
    })
  })

  it('renders overflow banner and suggest button when overflowed', async () => {
    render(<MemoryRouter><Settings /></MemoryRouter>)
    await waitFor(() => expect(screen.getByTestId('memory-overflow-banner')).toBeInTheDocument())
    expect(screen.getByTestId('suggest-topics-button')).toBeInTheDocument()
  })

  it('suggest-topics button renders the topic list with checkboxes', async () => {
    render(<MemoryRouter><Settings /></MemoryRouter>)
    await waitFor(() => expect(screen.getByTestId('suggest-topics-button')).toBeInTheDocument())
    fireEvent.click(screen.getByTestId('suggest-topics-button'))
    await waitFor(() => expect(screen.getByTestId('suggested-topics-list')).toBeInTheDocument())
    expect(screen.getByText('coding')).toBeInTheDocument()
    expect(screen.getAllByRole('checkbox').length).toBe(2)
  })

  it('Move button calls api.post with selected bullet_texts', async () => {
    render(<MemoryRouter><Settings /></MemoryRouter>)
    await waitFor(() => expect(screen.getByTestId('suggest-topics-button')).toBeInTheDocument())
    fireEvent.click(screen.getByTestId('suggest-topics-button'))
    await waitFor(() => expect(screen.getByTestId('suggested-topics-list')).toBeInTheDocument())

    const checkboxes = screen.getAllByRole('checkbox')
    fireEvent.click(checkboxes[0])
    fireEvent.click(checkboxes[1])

    const moveBtn = screen.getByTestId('apply-split-coding')
    expect(moveBtn).not.toBeDisabled()
    fireEvent.click(moveBtn)

    await waitFor(() => {
      expect(api.post).toHaveBeenCalledWith('/memory/user/split-topic', {
        bullet_texts: ['fact 1', 'fact 2'],
        topic_name: 'coding'
      })
    })
  })
})

// ---------------------------------------------------------------------------
// →2777: loading the Settings page must never write the fetched os_name back
// to the server. fetchSettings used to apply the GET value through setOsName,
// whose store setter PATCHes /settings with whatever it is given. On a busy
// backend that GET can resolve AFTER the user already saved a new name, and
// the echo then overwrote the just-saved name on disk with the stale
// pre-save value. The browser pre-release check saw this as "OS name did not
// persist" while direct backend PATCHes kept working.
// ---------------------------------------------------------------------------
describe('Settings load path never echoes os_name back to the server (→2777)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useUpgradeStatusStore.getState().reset()
    exitDemoMode()
    useAppStore.setState({ osName: 'yourOS', darkMode: true })
  })

  function osNamePatchCalls() {
    return mockedApiPatch.mock.calls.filter(
      ([path, body]) =>
        path === '/settings' &&
        !!body &&
        typeof body === 'object' &&
        'os_name' in (body as Record<string, unknown>)
    )
  }

  it('applies the fetched os_name to the input without PATCHing it back', async () => {
    vi.mocked(api.get).mockImplementation((path: string) =>
      path === '/settings' ? Promise.resolve({ os_name: 'savedOS' }) : Promise.resolve({})
    )
    renderSettings()
    // The fetched name reaches the input...
    expect(await screen.findByDisplayValue('savedOS')).toBeInTheDocument()
    // ...but reading must never write: no os_name PATCH may fire on load.
    expect(osNamePatchCalls()).toHaveLength(0)
  })

  it('a slow settings fetch never overwrites a name typed while it was loading', async () => {
    let resolveSettings: (v: unknown) => void = () => {}
    vi.mocked(api.get).mockImplementation((path: string) =>
      path === '/settings'
        ? new Promise((r) => {
            resolveSettings = r
          })
        : Promise.resolve({})
    )
    renderSettings()

    // The user renames their OS while GET /settings is still in flight.
    const input = screen.getByDisplayValue('yourOS')
    fireEvent.change(input, { target: { value: 'freshOS' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(useAppStore.getState().osName).toBe('freshOS')

    // The stale reply lands after the save.
    await act(async () => {
      resolveSettings({ os_name: 'staleOS' })
    })

    // The typed name wins, in the store and on the wire: nothing may have
    // PATCHed the stale name back to the server.
    expect(useAppStore.getState().osName).toBe('freshOS')
    const staleEchoes = osNamePatchCalls().filter(
      ([, body]) => (body as { os_name?: string }).os_name === 'staleOS'
    )
    expect(staleEchoes).toHaveLength(0)
  })

  // →2777 round 3: typing updates the store synchronously, but the
  // re-render that refreshes the Enter/blur handler's closure can lag on
  // a loaded machine. When Enter arrives before that re-render commits,
  // the handler still holds the PREVIOUS name and saves it 400-600ms
  // after the keystroke's own save, overwriting the fresh name on disk.
  it('a fast Enter saves the name just typed, never the previous render’s name (→2777)', () => {
    vi.mocked(api.get).mockImplementation(() => Promise.resolve({}))
    useAppStore.setState({ osName: 'oldOS' })
    renderSettings()
    const input = screen.getByDisplayValue('oldOS')

    // Update the store the way a keystroke does, but WITHOUT letting React
    // commit the re-render first (no act wrapper, on purpose): the key
    // event below dispatches against the last committed render, whose
    // handler closure still holds 'oldOS'.
    useAppStore.setState({ osName: 'newOS' })
    fireEvent.keyDown(input, { key: 'Enter' })

    const osPatches = osNamePatchCalls()
    // The save fired by Enter must carry the name that was just typed...
    expect(osPatches[osPatches.length - 1]).toEqual(['/settings', { os_name: 'newOS' }])
    // ...and the previous name must never be written at all.
    const staleWrites = osPatches.filter(
      ([, body]) => (body as { os_name?: string }).os_name === 'oldOS'
    )
    expect(staleWrites).toHaveLength(0)
  })
})

// ---------------------------------------------------------------------------
// →2778: the same load-echo bug as →2777 remained for three more fields. The
// settings GET applied accent_color, default_model, and a since-removed terminology flag via
// their store setters (setAccentColor, setDefaultChatModel, and others),
// and every one of those setters PATCHes its value straight back to /settings.
// On a busy backend the GET can resolve after the user already saved a new
// value, so the stale reply overwrote the just-saved value on disk. The load
// path must apply fetched values without writing anything back, and it must
// skip a reply that raced a user edit (same snapshot guard as os_name).
// ---------------------------------------------------------------------------
describe('Settings load path never echoes accent color or default model back to the server (→2778)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useUpgradeStatusStore.getState().reset()
    exitDemoMode()
    resetSettingsWriteBarrier()
    useAppStore.setState({
      osName: 'yourOS',
      darkMode: true,
      accentColor: 'blue',
      defaultChatModel: 'claude',
    })
  })

  function patchCallsWith(field: string) {
    return mockedApiPatch.mock.calls.filter(
      ([path, body]) =>
        path === '/settings' &&
        !!body &&
        typeof body === 'object' &&
        field in (body as Record<string, unknown>)
    )
  }

  it('applies the fetched accent color to the store without PATCHing it back', async () => {
    vi.mocked(api.get).mockImplementation((path: string) =>
      path === '/settings' ? Promise.resolve({ accent_color: 'pink' }) : Promise.resolve({})
    )
    renderSettings()
    // The fetched color reaches the store...
    await waitFor(() => expect(useAppStore.getState().accentColor).toBe('pink'))
    // ...but reading must never write: no accent_color PATCH may fire on load.
    expect(patchCallsWith('accent_color')).toHaveLength(0)
  })

  it('applies the fetched default model to the store without PATCHing it back', async () => {
    vi.mocked(api.get).mockImplementation((path: string) =>
      path === '/settings' ? Promise.resolve({ default_model: '@gemini' }) : Promise.resolve({})
    )
    renderSettings()
    await waitFor(() => expect(useAppStore.getState().defaultChatModel).toBe('gemini'))
    expect(patchCallsWith('default_model')).toHaveLength(0)
  })

  it('the provider fallback for the default model also never PATCHes it back', async () => {
    // No default_model saved yet: the load path derives one from provider.
    // Deriving is fine; writing the derived value back to the server is not.
    vi.mocked(api.get).mockImplementation((path: string) =>
      path === '/settings' ? Promise.resolve({ provider: 'Google Gemini' }) : Promise.resolve({})
    )
    renderSettings()
    await waitFor(() => expect(useAppStore.getState().defaultChatModel).toBe('gemini'))
    expect(patchCallsWith('default_model')).toHaveLength(0)
  })

  it('a slow settings fetch never overwrites values changed while it was loading', async () => {
    let resolveSettings: (v: unknown) => void = () => {}
    vi.mocked(api.get).mockImplementation((path: string) =>
      path === '/settings'
        ? new Promise((r) => {
            resolveSettings = r
          })
        : Promise.resolve({})
    )
    renderSettings()

    // While GET /settings is still in flight the user changes both:
    // the accent color through the picker, the model through its
    // store setter (the path ChatPanel uses).
    const orangeDots = screen.getAllByRole('button').filter((btn) =>
      btn.className.includes('rounded-full') && btn.className.includes('bg-orange-500')
    )
    fireEvent.click(orangeDots[0])
    useAppStore.getState().setDefaultChatModel('gemini')
    expect(useAppStore.getState().accentColor).toBe('orange')

    // The stale reply lands after those saves.
    await act(async () => {
      resolveSettings({ accent_color: 'pink', default_model: '@claude' })
    })

    // The user's picks win in the store...
    expect(useAppStore.getState().accentColor).toBe('orange')
    expect(useAppStore.getState().defaultChatModel).toBe('gemini')
    // ...and on the wire: nothing may have written the stale values back.
    const staleAccent = patchCallsWith('accent_color').filter(
      ([, body]) => (body as { accent_color?: string }).accent_color === 'pink'
    )
    const staleModel = patchCallsWith('default_model').filter(
      ([, body]) => (body as { default_model?: string }).default_model === '@claude'
    )
    expect(staleAccent).toHaveLength(0)
    expect(staleModel).toHaveLength(0)
  })

  // →2778: barrier tests: a save on the wire before fetchStartedAt must block
  // the fetched reply even when the local value did not change during the request

  it('a fetch reply that arrived while an accent_color save was on the wire is discarded (→2778)', async () => {
    let resolveSettings: (v: unknown) => void = () => {}
    vi.mocked(api.get).mockImplementation((path: string) =>
      path === '/settings'
        ? new Promise((r) => { resolveSettings = r })
        : Promise.resolve({})
    )
    // Arm barrier before the component mounts so fetchStartedAt is captured after it
    recordSettingsWriteStart(['accent_color'])
    try {
      renderSettings()
      await act(async () => {
        resolveSettings({ accent_color: 'pink' })
      })
      expect(useAppStore.getState().accentColor).toBe('blue')
    } finally {
      recordSettingsWriteSettled(['accent_color'])
    }
  })

  it('a fetch reply that arrived while a dark_mode save was on the wire is discarded (→2778)', async () => {
    let resolveSettings: (v: unknown) => void = () => {}
    vi.mocked(api.get).mockImplementation((path: string) =>
      path === '/settings'
        ? new Promise((r) => { resolveSettings = r })
        : Promise.resolve({})
    )
    recordSettingsWriteStart(['dark_mode'])
    try {
      renderSettings()
      await act(async () => {
        resolveSettings({ dark_mode: false })
      })
      // dark_mode was true in beforeEach; barrier should have blocked the stale false
      expect(useAppStore.getState().darkMode).toBe(true)
    } finally {
      recordSettingsWriteSettled(['dark_mode'])
    }
  })

  it('a fetch reply that arrived while a default_model save was on the wire is discarded (→2778)', async () => {
    let resolveSettings: (v: unknown) => void = () => {}
    vi.mocked(api.get).mockImplementation((path: string) =>
      path === '/settings'
        ? new Promise((r) => { resolveSettings = r })
        : Promise.resolve({})
    )
    recordSettingsWriteStart(['default_model'])
    try {
      renderSettings()
      await act(async () => {
        resolveSettings({ default_model: '@gemini' })
      })
      expect(useAppStore.getState().defaultChatModel).toBe('claude')
    } finally {
      recordSettingsWriteSettled(['default_model'])
    }
  })

})

// ---------------------------------------------------------------------------
// →2925: the S021 "Add tools" installer (McpInstaller) was built with passing
// tests but never mounted on any screen, so users could not reach the
// per-server "Allow in chat" checkbox. It now lives in the Connections tab of
// Settings, between the connection pills and the custom tack commands card.
// ---------------------------------------------------------------------------
describe('Settings mounts the MCP tool installer (S021, →2925)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useUpgradeStatusStore.getState().reset()
    exitDemoMode()
    useAppStore.setState({
      osName: 'yourOS',
      darkMode: true,
      accentColor: 'blue',
      features: [{ label: 'Chat', enabled: true }],
    })
  })

  it('renders the installer in the Tools section', async () => {
    renderSettings()
    const installer = await screen.findByTestId('mcp-installer')
    expect(installer.closest('[data-settings-group]')).toHaveAttribute('data-settings-group', 'apps')
  })

  it('shows the Allow in chat checkbox for an installed server on the settings screen', async () => {
    vi.mocked(api.get).mockImplementation((path: string) => {
      if (path === '/mcp/catalog') {
        return Promise.resolve({
          catalog: [
            { name: 'Slack', description: 'Send messages and read channels', icon: 'forum', npm_package: '@modelcontextprotocol/server-slack', requires_auth: false },
          ],
        })
      }
      if (path === '/mcp/installed') return Promise.resolve({ installed: ['Slack'] })
      if (path === '/settings') return Promise.resolve({ mcp_servers: [] })
      return Promise.resolve({})
    })
    renderSettings()
    const box = await screen.findByTestId('mcp-allow-chat-Slack')
    expect((box as HTMLInputElement).checked).toBe(false)
    expect(screen.getByTestId('mcp-allow-chat-warning').textContent).toContain('chat can read from and act on')
  })

  it('MOUNT REGRESSION: Settings.tsx keeps the McpInstaller import and mount', () => {
    // Guards against the failure mode that orphaned this component once
    // already: the component file existed with passing tests while no screen
    // imported it, and a dead-code sweep nearly deleted it. If the mount is
    // removed the render tests above also fail, but this one names the exact
    // cause instead of a missing testid.
    const candidates = ['src/pages/Settings.tsx', 'app/src/pages/Settings.tsx']
    const sourcePath = candidates.find((c) => fs.existsSync(c))
    expect(sourcePath, 'could not locate the Settings.tsx source file').toBeTruthy()
    const source = fs.readFileSync(sourcePath!, 'utf8')
    expect(source).toContain("import McpInstaller from '../components/McpInstaller'")
    expect(source).toContain('<McpInstaller')
  })
})

describe('Settings: Delete all data confirmation', () => {
  it('calls DELETE /settings/data?confirm=true when confirmed', async () => {
    vi.clearAllMocks()
    const reloadMock = vi.fn()
    Object.defineProperty(window, 'location', {
      configurable: true,
      writable: true,
      value: { ...window.location, reload: reloadMock },
    })
    renderSettings()
    fireEvent.click(screen.getByRole('button', { name: 'Workspace & Sync' }))

    fireEvent.click(screen.getByTestId('delete-all-data-button'))
    const confirmBtn = await screen.findByRole('button', { name: 'Delete everything' })
    fireEvent.click(confirmBtn)

    await waitFor(() => {
      expect(api.delete).toHaveBeenCalledWith('/settings/data?confirm=true')
    })
  })
})

describe('Settings: paid use is opt-in', () => {
  const renderWith = async (settings: Record<string, unknown>) => {
    vi.clearAllMocks()
    vi.mocked(api.get).mockImplementation((path: string) => Promise.resolve(path === '/settings' ? settings : {}))
    vi.mocked(api.patch).mockResolvedValue({})
    render(<MemoryRouter><Settings /></MemoryRouter>)
    return screen.findByTestId('paid-fallback-toggle')
  }

  it('is off by default and saves when turned on', async () => {
    const toggle = await renderWith({})
    expect(toggle).toHaveAttribute('aria-checked', 'false')
    fireEvent.click(toggle)
    expect(api.patch).toHaveBeenCalledWith('/settings', { allow_paid_fallback: true })
  })

  it('shows a saved choice', async () => {
    const toggle = await renderWith({ allow_paid_fallback: true })
    await waitFor(() => expect(toggle).toHaveAttribute('aria-checked', 'true'))
  })
})

describe('Settings: remote phone and native iOS hygiene, disconnect, and iOS push', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useUpgradeStatusStore.getState().reset()
    exitDemoMode()
    mockIsNativeIos.mockReturnValue(false)
    mockIsLikelyRemoteOrigin.mockReturnValue(false)
    mockApiFetch.mockReset()
    mockRegisterNativeApnsPush.mockResolvedValue({ ok: true })
    mockUnregisterNativeApnsPush.mockResolvedValue(undefined)
    mockIsNativePushOptedOut.mockResolvedValue(false)
    mockSetNativePushOptedOut.mockResolvedValue(undefined)
    mockKeychainGet.mockResolvedValue(null)
    mockClearAllRemoteClientState.mockResolvedValue(undefined)
    exitDemoMode()
    vi.mocked(api.get).mockImplementation((path: string) => {
      if (path === '/secrets/key-status') {
        return Promise.resolve({ google_oauth_available: true, google_connected: false })
      }
      if (path === '/chatgpt/status') {
        return Promise.resolve({ state: 'needs_sign_in' })
      }
      return Promise.resolve({})
    })
  })

  it('hides PhoneAccessSettings and Delete all data, replaces Mac OAuth buttons with Connect on your Mac, and runs safe Disconnect on remote phone', async () => {
    mockIsLikelyRemoteOrigin.mockReturnValue(true)
    mockApiFetch.mockResolvedValue(new Response(JSON.stringify({ ok: true }), { status: 200 }))

    const switchListener = vi.fn()
    window.addEventListener('youros-session-switch', switchListener)

    try {
      renderSettings()

      // Codex tab replaces ChatGPT plan OAuth with Connect on your Mac
      fireEvent.click(screen.getByTestId('provider-tab-codex'))
      expect(screen.getByTestId('codex-remote-connect-note')).toHaveTextContent('Connect on your Mac')
      expect(screen.queryByRole('button', { name: 'Continue with ChatGPT' })).not.toBeInTheDocument()

      // Connected Apps -> Google replaces Connect Google with Connect on your Mac
      fireEvent.click(screen.getByTestId('pill-google'))
      expect(await screen.findByTestId('google-remote-connect-note')).toHaveTextContent('Connect on your Mac')
      expect(screen.queryByTestId('google-connect-btn')).not.toBeInTheDocument()

      // The phone section hides PhoneAccessSettings and Delete all data, shows Disconnect card
      fireEvent.click(screen.getByRole('button', { name: 'Phone & iPad' }))
      expect(screen.queryByRole('button', { name: 'Advanced' })).not.toBeInTheDocument()

      expect(screen.queryByTestId('phone-access-settings')).not.toBeInTheDocument()
      expect(screen.queryByTestId('delete-all-data-button')).not.toBeInTheDocument()
      expect(screen.getByTestId('remote-disconnect-card')).toBeInTheDocument()

      fireEvent.click(screen.getByTestId('disconnect-device-button'))

      await waitFor(() => {
        expect(mockClearAllRemoteClientState).toHaveBeenCalledTimes(1)
        expect(switchListener).toHaveBeenCalledTimes(1)
      })
      expect(mockApiFetch).toHaveBeenCalledWith(
        '/api/remote-access/logout',
        expect.objectContaining({ method: 'POST' }),
      )
      expect(api.delete).not.toHaveBeenCalled()
    } finally {
      window.removeEventListener('youros-session-switch', switchListener)
    }
  })

  it('shows device-neutral This device disconnect (with APNs unregister) and iOS Push Notifications toggle with opt-out persistence on native iOS', async () => {
    mockIsNativeIos.mockReturnValue(true)
    mockIsLikelyRemoteOrigin.mockReturnValue(true)
    mockKeychainGet.mockResolvedValue(null)
    mockApiFetch.mockImplementation(async (url: string) => {
      if (url === '/api/remote-access/session') {
        return new Response(JSON.stringify({ is_remote: true, authenticated: true, permission: 'control' }), { status: 200 })
      }
      return new Response(JSON.stringify({ result: 'ok' }), { status: 200 })
    })

    const switchListener = vi.fn()
    window.addEventListener('youros-session-switch', switchListener)

    try {
      renderSettings()
      fireEvent.click(screen.getByRole('button', { name: 'Phone & iPad' }))
      expect(screen.queryByRole('button', { name: 'Advanced' })).not.toBeInTheDocument()

      expect(screen.queryByTestId('phone-access-settings')).not.toBeInTheDocument()
      expect(screen.queryByTestId('delete-all-data-button')).not.toBeInTheDocument()
      const disconnectCard = screen.getByTestId('remote-disconnect-card')
      expect(disconnectCard).toHaveTextContent('This device')
      expect(disconnectCard).not.toHaveTextContent('This iPhone')

      const iosPushToggle = await screen.findByTestId('ios-push-toggle')
      expect(iosPushToggle).toHaveAttribute('aria-checked', 'false')
      expect(screen.getByTestId('ios-push-pwa-note')).toHaveTextContent(/Home Screen web app/i)

      // Turn iOS Push ON
      fireEvent.click(iosPushToggle)
      await waitFor(() => {
        expect(mockRegisterNativeApnsPush).toHaveBeenCalledTimes(1)
        expect(mockSetNativePushOptedOut).toHaveBeenCalledWith(false)
        expect(iosPushToggle).toHaveAttribute('aria-checked', 'true')
      })

      // Turn iOS Push OFF
      fireEvent.click(iosPushToggle)
      await waitFor(() => {
        expect(mockUnregisterNativeApnsPush).toHaveBeenCalledTimes(1)
        expect(mockSetNativePushOptedOut).toHaveBeenCalledWith(true)
        expect(iosPushToggle).toHaveAttribute('aria-checked', 'false')
      })

      // Disconnect device unregisters APNs, calls logout, clears state, dispatches session switch
      fireEvent.click(screen.getByTestId('disconnect-device-button'))
      await waitFor(() => {
        expect(mockUnregisterNativeApnsPush).toHaveBeenCalledTimes(2)
        expect(mockClearAllRemoteClientState).toHaveBeenCalledTimes(1)
        expect(switchListener).toHaveBeenCalledTimes(1)
      })
    } finally {
      window.removeEventListener('youros-session-switch', switchListener)
    }
  })

  it('guards Demo Mode preference writes so localStorage is never overwritten in Demo Mode', async () => {
    localStorage.setItem('myos-accent-color', 'pink')
    localStorage.setItem('myos-os-name', 'PrivateMacOS')
    localStorage.setItem('myos-dark-mode', 'false')
    localStorage.setItem('myos-default-chat-model', 'gemini')

    enterDemoMode()
    vi.mocked(api.get).mockImplementation((path: string) => {
      if (path === '/settings') {
        return Promise.resolve({
          accent_color: 'blue',
          os_name: 'Demo Workspace',
          dark_mode: true,
          default_model: '@claude',
        })
      }
      return Promise.resolve({})
    })

    try {
      renderSettings()
      await waitFor(() => {
        expect(api.get).toHaveBeenCalledWith('/settings')
      })
      expect(localStorage.getItem('myos-accent-color')).toBe('pink')
      expect(localStorage.getItem('myos-os-name')).toBe('PrivateMacOS')
      expect(localStorage.getItem('myos-dark-mode')).toBe('false')
      expect(localStorage.getItem('myos-default-chat-model')).toBe('gemini')
    } finally {
      exitDemoMode()
    }
  })

  it('hides iOS Push Notifications toggle for view-only devices', async () => {
    mockIsNativeIos.mockReturnValue(true)
    mockIsLikelyRemoteOrigin.mockReturnValue(true)
    mockApiFetch.mockImplementation(async (url: string) => {
      if (url === '/api/remote-access/session') {
        return new Response(
          JSON.stringify({ is_remote: true, authenticated: true, permission: 'view' }),
          { status: 200 },
        )
      }
      return new Response(JSON.stringify({}), { status: 200 })
    })

    renderSettings()
    fireEvent.click(screen.getByRole('button', { name: 'Phone & iPad' }))
      expect(screen.queryByRole('button', { name: 'Advanced' })).not.toBeInTheDocument()

    await waitFor(() => {
      expect(screen.queryByTestId('ios-push-notifications-row')).not.toBeInTheDocument()
    })
  })

  it('keeps iOS Push toggle ON and shows an error when Mac rejects unregister', async () => {
    mockIsNativeIos.mockReturnValue(true)
    mockIsLikelyRemoteOrigin.mockReturnValue(true)
    mockKeychainGet.mockResolvedValue('apns-token-123')
    mockApiFetch.mockImplementation(async (url: string) => {
      if (url === '/api/remote-access/session') {
        return new Response(
          JSON.stringify({ is_remote: true, authenticated: true, permission: 'control' }),
          { status: 200 },
        )
      }
      if (url === '/api/push/unregister-apns') {
        return new Response(JSON.stringify({ detail: 'Mac error' }), { status: 500 })
      }
      return new Response(JSON.stringify({}), { status: 200 })
    })
    mockUnregisterNativeApnsPush.mockImplementation(async (unregisterWithMac) => {
      await unregisterWithMac('apns-token-123')
    })

    renderSettings()
    fireEvent.click(screen.getByRole('button', { name: 'Phone & iPad' }))
      expect(screen.queryByRole('button', { name: 'Advanced' })).not.toBeInTheDocument()

    const toggle = await screen.findByTestId('ios-push-toggle')
    await waitFor(() => {
      expect(toggle).toHaveAttribute('aria-checked', 'true')
    })

    fireEvent.click(toggle)

    expect(await screen.findByTestId('ios-push-help-message')).toHaveTextContent(
      /Could not turn off iOS notifications/i,
    )
    expect(toggle).toHaveAttribute('aria-checked', 'true')
    expect(mockSetNativePushOptedOut).not.toHaveBeenCalled()
  })

  it('still disconnects locally and shows a warning when Mac is unreachable during logout', async () => {
    mockIsNativeIos.mockReturnValue(true)
    mockIsLikelyRemoteOrigin.mockReturnValue(true)
    mockApiFetch.mockImplementation(async (url: string) => {
      if (url === '/api/remote-access/logout') {
        throw new Error('Network unreachable')
      }
      return new Response(JSON.stringify({}), { status: 200 })
    })

    const switchEvents: CustomEvent[] = []
    const switchListener = (e: Event) => switchEvents.push(e as CustomEvent)
    window.addEventListener('youros-session-switch', switchListener)

    try {
      renderSettings()
      fireEvent.click(screen.getByRole('button', { name: 'Phone & iPad' }))
      expect(screen.queryByRole('button', { name: 'Advanced' })).not.toBeInTheDocument()

      fireEvent.click(screen.getByTestId('disconnect-device-button'))

      await waitFor(() => {
        expect(mockClearAllRemoteClientState).toHaveBeenCalledTimes(1)
        expect(switchEvents).toHaveLength(1)
      })

      const expectedWarning =
        'Disconnected on this device. Your Mac could not be reached, so revoke this device in yourOS Settings on your Mac when it wakes up.'
      expect(screen.getByTestId('disconnect-device-warning')).toHaveTextContent(expectedWarning)
      expect(switchEvents[0].detail).toEqual({
        reason: 'disconnect',
        warning: expectedWarning,
      })
    } finally {
      window.removeEventListener('youros-session-switch', switchListener)
    }
  })

  describe('Independent review before merge settings', () => {
    it('hydrates review gate fields, disables toggle until a reviewer is selected, and patches settings on changes', async () => {
      vi.mocked(api.get).mockImplementation((path: string) => {
        if (path === '/settings') {
          return Promise.resolve({
            review_gate_enabled: false,
            review_gate_reviewer: null,
            review_gate_max_revisions: 2,
          })
        }
        return Promise.resolve({})
      })

      try {
        renderSettings()
        fireEvent.click(screen.getByRole('button', { name: 'Permissions & Safety' }))

        const card = await screen.findByTestId('review-gate-settings-card')
        expect(card).toHaveTextContent('Independent review before merge')

        const toggle = screen.getByTestId('review-gate-enabled-toggle')
        expect(toggle).toHaveAttribute('aria-checked', 'false')
        expect(toggle).toBeDisabled()

        // Gemini option includes paid API key or eligible Workspace account note
        expect(screen.getByTestId('review-gate-reviewer-gemini')).toHaveTextContent(
          'Gemini (requires paid API key or eligible Workspace account)'
        )

        // Pick Codex -> patches reviewer and shows OpenAI disclosure
        fireEvent.click(screen.getByTestId('review-gate-reviewer-codex'))
        expect(mockedApiPatch).toHaveBeenCalledWith('/settings', { review_gate_reviewer: 'codex' })
        expect(screen.getByTestId('review-gate-provider-disclosure')).toHaveTextContent(/OpenAI/)

        // Now toggle is enabled and patches review_gate_enabled
        expect(toggle).not.toBeDisabled()
        fireEvent.click(toggle)
        expect(mockedApiPatch).toHaveBeenCalledWith('/settings', { review_gate_enabled: true })
        expect(toggle).toHaveAttribute('aria-checked', 'true')

        // Switch reviewer to Claude -> Anthropic disclosure
        fireEvent.click(screen.getByTestId('review-gate-reviewer-claude'))
        expect(mockedApiPatch).toHaveBeenCalledWith('/settings', { review_gate_reviewer: 'claude' })
        expect(screen.getByTestId('review-gate-provider-disclosure')).toHaveTextContent(/Anthropic/)

        // Switch reviewer to Gemini -> Google disclosure
        fireEvent.click(screen.getByTestId('review-gate-reviewer-gemini'))
        expect(mockedApiPatch).toHaveBeenCalledWith('/settings', { review_gate_reviewer: 'gemini' })
        expect(screen.getByTestId('review-gate-provider-disclosure')).toHaveTextContent(/Google/)

        // Change max revisions -> patches review_gate_max_revisions
        const select = screen.getByTestId('review-gate-max-revisions-select') as HTMLSelectElement
        expect(select.value).toBe('2')
        fireEvent.change(select, { target: { value: '4' } })
        expect(mockedApiPatch).toHaveBeenCalledWith('/settings', { review_gate_max_revisions: 4 })
      } finally {
        vi.mocked(api.get).mockResolvedValue({})
      }
    })

    it('hydrates enabled state, reviewer, and max revisions from GET /settings', async () => {
      vi.mocked(api.get).mockImplementation((path: string) => {
        if (path === '/settings') {
          return Promise.resolve({
            review_gate_enabled: true,
            review_gate_reviewer: 'codex',
            review_gate_max_revisions: 3,
          })
        }
        return Promise.resolve({})
      })

      try {
        renderSettings()
        fireEvent.click(screen.getByRole('button', { name: 'Permissions & Safety' }))

        await waitFor(() => {
          expect(screen.getByTestId('review-gate-enabled-toggle')).toHaveAttribute('aria-checked', 'true')
        })
        expect((screen.getByTestId('review-gate-max-revisions-select') as HTMLSelectElement).value).toBe('3')
        expect(screen.getByTestId('review-gate-provider-disclosure')).toHaveTextContent(/OpenAI/)
      } finally {
        vi.mocked(api.get).mockResolvedValue({})
      }
    })

    it('hydrates and saves visual preview settings, validates loopback URL, and shows calm note when Playwright is unavailable', async () => {
      vi.mocked(api.get).mockImplementation((path: string) => {
        if (path === '/settings') {
          return Promise.resolve({
            review_gate_enabled: true,
            review_gate_reviewer: 'codex',
            review_gate_max_revisions: 2,
            review_gate_visual_preview_enabled: false,
            review_gate_preview_url: '',
          })
        }
        if (path === '/review-gate/status') {
          return Promise.resolve({ playwright_available: false })
        }
        return Promise.resolve({})
      })

      try {
        renderSettings()
        fireEvent.click(screen.getByRole('button', { name: 'Permissions & Safety' }))

        const previewToggle = await screen.findByTestId('review-gate-visual-preview-toggle')
        expect(previewToggle).toHaveAttribute('aria-checked', 'false')
        fireEvent.click(previewToggle)
        expect(mockedApiPatch).toHaveBeenCalledWith('/settings', { review_gate_visual_preview_enabled: true })

        const urlInput = screen.getByTestId('review-gate-preview-url-input') as HTMLInputElement
        expect(urlInput.className).toContain('text-base')

        // Non-loopback URL is rejected inline without patching settings
        mockedApiPatch.mockClear()
        fireEvent.change(urlInput, { target: { value: 'https://example.com/app' } })
        fireEvent.click(screen.getByTestId('review-gate-preview-url-save'))
        expect(screen.getByTestId('review-gate-preview-url-error')).toHaveTextContent(/localhost|127\.0\.0\.1/i)
        expect(mockedApiPatch).not.toHaveBeenCalled()

        // Valid loopback URL saves cleanly
        fireEvent.change(urlInput, { target: { value: 'http://127.0.0.1:5173' } })
        fireEvent.click(screen.getByTestId('review-gate-preview-url-save'))
        expect(mockedApiPatch).toHaveBeenCalledWith('/settings', { review_gate_preview_url: 'http://127.0.0.1:5173' })

        await waitFor(() => {
          expect(screen.getByTestId('review-gate-playwright-note')).toHaveTextContent(/Playwright/i)
        })
      } finally {
        vi.mocked(api.get).mockResolvedValue({})
      }
    })
  })

  describe('Webhook triggers and scoped secret proxy panels in Preferences', () => {
    it('mounts WebhookTriggersPanel and SecretProxyPanel on local Mac, hides them on real remote phone, and shows them in Demo Mode', async () => {
      vi.mocked(api.get).mockImplementation((path: string) => {
        if (path === '/webhooks') {
          return Promise.resolve({
            webhooks: [
              {
                id: 'wh-1',
                name: 'CI failures',
                source: 'github',
                enabled: true,
                event_filter: 'workflow_run',
                conclusion_filter: 'failure',
                action: 'create_task',
                secret_preview: 'wh_***1234',
                delivery_count: 2,
              },
            ],
          })
        }
        if (path === '/secret-proxy/rules') {
          return Promise.resolve({
            rules: [
              {
                id: 'sp-1',
                name: 'github-read',
                secret_name: 'GITHUB_TOKEN',
                allowed_hosts: ['api.github.com'],
                allowed_methods: ['GET'],
                inject_header: 'Authorization',
                inject_prefix: 'Bearer ',
                enabled: true,
              },
            ],
          })
        }
        if (path === '/secrets') {
          return Promise.resolve({
            secrets: [
              { name: 'GITHUB_TOKEN', available: true },
              { name: 'SENTRY_AUTH_TOKEN', available: true },
            ],
          })
        }
        return Promise.resolve({})
      })
      vi.mocked(api.post).mockImplementation((path: string) => {
        if (path === '/webhooks') {
          return Promise.resolve({
            webhook: {
              id: 'wh-2',
              name: 'PR checks',
              source: 'github',
              enabled: true,
              event_filter: 'workflow_run',
              conclusion_filter: 'failure',
              action: 'create_task',
            },
            secret: 'demo-one-time-signing-value',
          })
        }
        if (path === '/webhooks/wh-1/test') {
          return Promise.resolve({
            ok: true,
            dry_run: true,
            matched: true,
            action: 'create_task',
            preview_title: 'Investigate CI failure on main',
          })
        }
        if (path === '/secret-proxy/rules') {
          return Promise.resolve({
            rule: {
              id: 'sp-2',
              name: 'sentry-issues',
              secret_name: 'SENTRY_AUTH_TOKEN',
              allowed_hosts: ['sentry.io'],
              allowed_methods: ['GET'],
              inject_header: 'Authorization',
              inject_prefix: 'Bearer ',
              enabled: true,
            },
          })
        }
        return Promise.resolve({})
      })

      try {
        // 1. Local Mac: both panels visible in Preferences
        const { unmount } = renderSettings()
        fireEvent.click(screen.getByRole('button', { name: 'Workspace & Sync' }))

        const webhookPanel = await screen.findByTestId('webhook-triggers-panel')
        expect(webhookPanel).toHaveTextContent('CI failures')
        expect(webhookPanel).toHaveTextContent(/local|Tailscale|tunnel/i)

        // Create webhook -> sends X-YourOS-Confirm + confirm: true and reveals one-time secret
        fireEvent.change(screen.getByTestId('webhook-name-input'), { target: { value: 'PR checks' } })
        expect(screen.getByTestId('webhook-name-input').className).toContain('text-base')
        fireEvent.click(screen.getByTestId('webhook-create-btn'))

        await waitFor(() => {
          expect(api.post).toHaveBeenCalledWith(
            '/webhooks',
            expect.objectContaining({
              name: 'PR checks',
              action: 'create_task',
              confirm: true,
            }),
            { headers: { 'X-YourOS-Confirm': '1' } },
          )
        })
        expect(await screen.findByTestId('webhook-created-secret')).toHaveTextContent('demo-one-time-signing-value')

        // Dry-run test webhook
        fireEvent.click(screen.getByTestId('webhook-test-wh-1'))
        await waitFor(() => {
          expect(api.post).toHaveBeenCalledWith('/webhooks/wh-1/test', {})
        })
        expect(await screen.findByTestId('webhook-test-result-wh-1')).toHaveTextContent('Investigate CI failure on main')

        // Toggle webhook enabled
        fireEvent.click(screen.getByTestId('webhook-toggle-wh-1'))
        await waitFor(() => {
          expect(api.patch).toHaveBeenCalledWith(
            '/webhooks/wh-1',
            { enabled: false, confirm: true },
            { headers: { 'X-YourOS-Confirm': '1' } },
          )
        })

        // Delete webhook
        fireEvent.click(screen.getByTestId('webhook-delete-wh-1'))
        await waitFor(() => {
          expect(api.delete).toHaveBeenCalledWith('/webhooks/wh-1', {
            headers: { 'X-YourOS-Confirm': '1' },
          })
        })

        const selector = await screen.findByLabelText('Action to allow once')
        fireEvent.change(selector, { target: { value: 'review.override' } })
        vi.mocked(api.post).mockResolvedValueOnce({ action: 'review.override', seconds: 300 })
        fireEvent.click(screen.getByRole('button', { name: 'Allow once' }))
        const revoke = await screen.findByRole('button', { name: 'Revoke exception' })
        expect(screen.getByRole('status', { name: 'Approval exception' })).toHaveTextContent('Merge anyway')
        vi.mocked(api.post).mockResolvedValueOnce({ action: null, seconds: 0 })
        fireEvent.click(revoke)
        await waitFor(() => expect(screen.queryByText('Revoke exception')).toBeNull())

        // Secret proxy panel
        const proxyPanel = await screen.findByTestId('secret-proxy-panel')
        expect(proxyPanel).toHaveTextContent(
          'Keep API tokens out of agent prompts, transcripts, and tool responses. Agents call an allowlisted HTTPS rule by name instead of seeing the raw key.',
        )
        expect(proxyPanel).toHaveTextContent('github-read')

        fireEvent.change(screen.getByTestId('secret-proxy-name-input'), { target: { value: 'sentry-issues' } })
        expect(screen.getByTestId('secret-proxy-name-input').className).toContain('text-base')
        fireEvent.change(screen.getByTestId('secret-proxy-secret-select'), { target: { value: 'SENTRY_AUTH_TOKEN' } })
        fireEvent.change(screen.getByTestId('secret-proxy-hosts-input'), { target: { value: 'sentry.io' } })
        fireEvent.click(screen.getByTestId('secret-proxy-create-btn'))

        await waitFor(() => {
          expect(api.post).toHaveBeenCalledWith(
            '/secret-proxy/rules',
            expect.objectContaining({
              name: 'sentry-issues',
              secret_name: 'SENTRY_AUTH_TOKEN',
              allowed_hosts: ['sentry.io'],
              confirm: true,
            }),
            { headers: { 'X-YourOS-Confirm': '1' } },
          )
        })
        unmount()

        // 2. Real remote phone: hidden
        mockIsLikelyRemoteOrigin.mockReturnValue(true)
        const remoteRender = renderSettings()
        fireEvent.click(screen.getByRole('button', { name: 'Phone & iPad' }))
        expect(screen.queryByTestId('webhook-triggers-panel')).not.toBeInTheDocument()
        expect(screen.queryByTestId('secret-proxy-panel')).not.toBeInTheDocument()
        remoteRender.unmount()

        // 3. Demo Mode (even on remote origin): visible
        enterDemoMode()
        const demoRender = renderSettings()
        fireEvent.click(screen.getByRole('button', { name: 'Phone & iPad' }))
        expect(await screen.findByTestId('webhook-triggers-panel')).toBeInTheDocument()
        expect(await screen.findByTestId('secret-proxy-panel')).toBeInTheDocument()
        demoRender.unmount()
      } finally {
        exitDemoMode()
        mockIsLikelyRemoteOrigin.mockReturnValue(false)
        vi.mocked(api.get).mockResolvedValue({})
        vi.mocked(api.post).mockResolvedValue({})
      }
    })

    it('hides outbound API key signup links and The Arcade feature toggle on native iOS while keeping web unchanged', async () => {
      mockIsNativeIos.mockReturnValue(true)
      try {
        const iosView = renderSettings()

        // Claude tab: no "Get a key from Anthropic" external signup button
        expect(screen.queryByRole('button', { name: /Get a key from Anthropic/i })).toBeNull()

        // Gemini tab: no Google Cloud / AI Studio outbound key links
        fireEvent.click(screen.getByTestId('provider-tab-gemini'))
        expect(screen.queryByTestId('gemini-advanced-toggle')).toBeNull()
        expect(screen.queryByText(/Google AI Studio/i)).toBeNull()

        // Preferences tab: no "The Arcade" feature toggle
        fireEvent.click(screen.getByRole('button', { name: 'Phone & iPad' }))
      expect(screen.queryByRole('button', { name: 'Advanced' })).not.toBeInTheDocument()
        expect(screen.queryByTestId('feature-toggle-the-arcade')).toBeNull()
        iosView.unmount()
      } finally {
        mockIsNativeIos.mockReturnValue(false)
      }

      // Desktop web keeps both the Anthropic key link and Arcade feature toggle
      const webView = renderSettings()
      expect(screen.getByRole('button', { name: /Get a key from Anthropic/i })).toBeInTheDocument()
      fireEvent.click(screen.getByRole('button', { name: 'Workspace & Sync' }))
      expect(screen.getByTestId('feature-toggle-the-arcade')).toBeInTheDocument()
      webView.unmount()
    })

    it('renders Keep computer awake while plugged in toggle in Phone section and PATCHes keep_awake_on_ac', async () => {
      vi.mocked(api.get).mockImplementation((path: string) => {
        if (path === '/settings') {
          return Promise.resolve({ keep_awake_on_ac: false })
        }
        return Promise.resolve({})
      })
      try {
        // 1. Local desktop: visible, starts Off, clicking toggles and PATCHes { keep_awake_on_ac: true }
        const view = renderSettings()
        fireEvent.click(screen.getByRole('button', { name: 'Phone & iPad' }))

        const toggle = await screen.findByTestId('keep-awake-toggle')
        expect(toggle).toHaveAttribute('role', 'switch')
        expect(toggle).toHaveAttribute('aria-checked', 'false')
        expect(screen.getByText('Keep computer awake while plugged in')).toBeInTheDocument()
        expect(screen.getByTestId('keep-awake-status-pill')).toHaveTextContent('Off')

        fireEvent.click(toggle)

        await waitFor(() => {
          expect(mockedApiPatch).toHaveBeenCalledWith('/settings', { keep_awake_on_ac: true })
        })
        expect(toggle).toHaveAttribute('aria-checked', 'true')
        expect(screen.getByTestId('keep-awake-status-pill')).toHaveTextContent('Active while plugged in')
        view.unmount()

        // 2. Real remote phone: hidden
        mockIsLikelyRemoteOrigin.mockReturnValue(true)
        const remoteView = renderSettings()
        fireEvent.click(screen.getByRole('button', { name: 'Phone & iPad' }))
        expect(screen.queryByTestId('keep-awake-toggle')).not.toBeInTheDocument()
        remoteView.unmount()

        // 3. Demo Mode (even on remote origin): visible
        enterDemoMode()
        const demoView = renderSettings()
        fireEvent.click(screen.getByRole('button', { name: 'Phone & iPad' }))
        expect(await screen.findByTestId('keep-awake-toggle')).toBeInTheDocument()
        demoView.unmount()
      } finally {
        exitDemoMode()
        mockIsLikelyRemoteOrigin.mockReturnValue(false)
        vi.mocked(api.get).mockResolvedValue({})
      }
    })
  })

  describe('Settings search & Permissions & Safety', () => {
    it('renames Safety to Permissions & Safety in nav and section heading while preserving #safety and ?section=safety', () => {
      const { container, unmount } = render(
        <MemoryRouter initialEntries={['/settings?section=safety']}>
          <Settings />
        </MemoryRouter>,
      )
      const menu = within(screen.getByTestId('settings-menu'))
      expect(menu.getByRole('button', { name: 'Permissions & Safety' })).toHaveAttribute('data-section', 'safety')
      expect(menu.queryByRole('button', { name: 'Safety' })).not.toBeInTheDocument()
      expect(screen.getByTestId('settings-heading-safety')).toHaveTextContent('Permissions & Safety')
      expect(container.querySelector('[data-settings-group="safety"]')?.className).not.toBe('hidden')
      unmount()

      const hashView = render(
        <MemoryRouter initialEntries={['/settings#safety']}>
          <Settings />
        </MemoryRouter>,
      )
      expect(hashView.container.querySelector('[data-settings-group="safety"]')?.className).not.toBe('hidden')
    })

    it('filters desktop menu and mobile picker when searching "permissions", "memory", "API key", and "theme"', () => {
      renderSettings()
      const searchInput = screen.getByTestId('settings-search-input') as HTMLInputElement
      expect(searchInput.placeholder).toBe('Search settings...')

      const menuSections = () =>
        within(screen.getByTestId('settings-menu'))
          .getAllByRole('button')
          .map((btn) => btn.getAttribute('data-section'))

      const selectSections = () =>
        within(screen.getByTestId('settings-menu-select'))
          .getAllByRole('option')
          .filter((opt) => !(opt as HTMLOptionElement).disabled)
          .map((opt) => (opt as HTMLOptionElement).value)

      fireEvent.change(searchInput, { target: { value: 'permissions' } })
      expect(menuSections()).toEqual(['safety'])
      expect(selectSections()).toEqual(['safety'])
      expect(within(screen.getByTestId('settings-menu')).getByRole('button', { name: 'Permissions & Safety' })).toBeInTheDocument()

      fireEvent.change(searchInput, { target: { value: 'memory' } })
      expect(menuSections()).toEqual(['instructions'])
      expect(selectSections()).toEqual(['instructions'])

      fireEvent.change(searchInput, { target: { value: 'API key' } })
      expect(menuSections()).toEqual(['ai-accounts'])
      expect(selectSections()).toEqual(['ai-accounts'])

      fireEvent.change(searchInput, { target: { value: 'theme' } })
      expect(menuSections()).toEqual(['appearance'])
      expect(selectSections()).toEqual(['appearance'])
    })

    it('opens the matched section on Enter and clears the filter on Escape', () => {
      const { container } = renderSettings()
      const searchInput = screen.getByTestId('settings-search-input') as HTMLInputElement

      fireEvent.change(searchInput, { target: { value: 'quiet hours' } })
      expect(
        within(screen.getByTestId('settings-menu'))
          .getAllByRole('button')
          .map((btn) => btn.getAttribute('data-section')),
      ).toEqual(['appearance'])

      fireEvent.keyDown(searchInput, { key: 'Enter' })
      expect(container.querySelector('[data-settings-group="appearance"]')?.className).not.toBe('hidden')

      fireEvent.keyDown(searchInput, { key: 'Escape' })
      expect(searchInput.value).toBe('')
      expect(within(screen.getByTestId('settings-menu')).getAllByRole('button').length).toBe(7)
    })

    it('shows a clean empty state with a Clear search button when nothing matches', () => {
      renderSettings()
      const searchInput = screen.getByTestId('settings-search-input') as HTMLInputElement

      fireEvent.change(searchInput, { target: { value: 'zzzz-nonexistent-setting' } })
      expect(screen.getByTestId('settings-search-empty')).toBeInTheDocument()
      expect(screen.getByText('No matching settings')).toBeInTheDocument()
      expect(screen.queryByTestId('settings-menu')).not.toBeInTheDocument()

      fireEvent.click(screen.getByRole('button', { name: 'Clear search' }))
      expect(searchInput.value).toBe('')
      expect(screen.queryByTestId('settings-search-empty')).not.toBeInTheDocument()
      expect(within(screen.getByTestId('settings-menu')).getAllByRole('button').length).toBe(7)
    })
  })

  describe('Project decisions card', () => {
    it('shows active decision count, copyable mirror_path instruction line, opens drawer, and refreshes count on change', async () => {
      let activeCount = 2
      vi.mocked(api.get).mockImplementation(async (path: string) => {
        if (path === '/decisions/ledger') {
          return {
            active: Array.from({ length: activeCount }, (_, i) => ({
              id: `dec-${i + 1}`,
              key: `Topic ${i + 1}`,
              normalized_key: `topic-${i + 1}`,
              value: `Decision value ${i + 1}`,
              status: 'active',
              pinned: i === 0,
              revision: 1,
              source_provider: 'claude',
              timestamp: '2026-12-28T10:00:00Z',
            })),
            superseded: [],
            retired: [],
            active_count: activeCount,
            superseded_count: 0,
            retired_count: 0,
            history_count: 0,
            mirror_path: '.ostk/DECISIONS.md',
          }
        }
        return {}
      })
      mockedApiPost.mockImplementation(async (path: string) => {
        if (path === '/decisions/retire') {
          activeCount = 1
          return { ok: true, retired_key: 'topic-2', active_count: 1, history_count: 1 }
        }
        return { ok: true }
      })

      renderSettings()

      const card = await screen.findByTestId('settings-decisions-card')
      expect(card).toBeInTheDocument()
      await waitFor(() => {
        expect(screen.getByTestId('settings-decisions-count')).toHaveTextContent('2')
      })

      const mirrorLine = screen.getByTestId('settings-decisions-mirror-line')
      expect(mirrorLine).toHaveTextContent('.ostk/DECISIONS.md')
      expect(screen.getByTestId('settings-decisions-copy-mirror-btn')).toBeInTheDocument()

      fireEvent.click(screen.getByTestId('settings-decisions-manage-btn'))
      const drawer = await screen.findByTestId('memory-drawer')
      expect(drawer).toBeInTheDocument()
      expect(await screen.findByText('Decision value 2')).toBeInTheDocument()

      // Retiring a decision inside the drawer refreshes the Settings card count.
      fireEvent.click(screen.getByTestId('decision-retire-btn-topic-2'))
      await waitFor(() => {
        expect(screen.getByTestId('settings-decisions-count')).toHaveTextContent('1')
      })
    })

    it('opens the AI behavior section when navigated directly to /settings#decisions', async () => {
      vi.mocked(api.get).mockResolvedValue({})
      const { container } = render(
        <MemoryRouter initialEntries={['/settings#decisions']}>
          <Settings />
        </MemoryRouter>,
      )

      await waitFor(() => {
        expect(container.querySelector('[data-settings-group="instructions"]')?.className).not.toBe('hidden')
      })
      expect(screen.getByTestId('settings-decisions-card')).toBeInTheDocument()
    })

    it('renders active status, CLI Link/Unlink rows, portability warning, and refreshes on ACTIVE_REPO_CHANGED_EVENT', async () => {
      let currentProviders = [
        { id: 'claude', label: 'Claude Code', filename: 'CLAUDE.md' as const, exists: true, linked: true, managed_linked: true },
        { id: 'codex', label: 'Codex', filename: 'AGENTS.md' as const, exists: true, linked: false, managed_linked: false },
        { id: 'gemini', label: 'Gemini CLI', filename: 'GEMINI.md' as const, exists: true, linked: true, managed_linked: false },
      ]
      let displayMirrorPath = '~/.youros/decisions/demo-1234abcd/DECISIONS.md'
      let rawMirrorPath = '/Users/demo/.youros/decisions/demo-1234abcd/DECISIONS.md'
      let isPortable = false
      let cliLinksCalls = 0

      vi.mocked(api.get).mockImplementation(async (path: string) => {
        if (path === '/decisions/ledger') {
          return {
            active: [],
            superseded: [],
            retired: [],
            active_count: 0,
            mirror_path: rawMirrorPath,
            display_mirror_path: displayMirrorPath,
          }
        }
        if (path === '/decisions/cli-links') {
          cliLinksCalls += 1
          return {
            repo_root: '/tmp/sample-repo',
            mirror_path: rawMirrorPath,
            display_mirror_path: displayMirrorPath,
            is_portable: isPortable,
            portability_warning: isPortable ? null : 'Stored outside the repo until ostk is initialized.',
            providers: currentProviders.map((p) => ({ ...p })),
          }
        }
        return {}
      })
      mockedApiPost.mockImplementation(async (path: string, body?: unknown) => {
        if (path === '/decisions/cli-links') {
          const req = body as { target: 'CLAUDE.md' | 'AGENTS.md' | 'GEMINI.md'; action: 'link' | 'unlink' }
          currentProviders = currentProviders.map((p) =>
            p.filename === req.target
              ? {
                  ...p,
                  exists: true,
                  linked: req.action === 'link',
                  managed_linked: req.action === 'link',
                }
              : p,
          )
          return {
            ok: true,
            target: req.target,
            action: req.action,
            already_linked: false,
            removed: req.action === 'unlink',
            repo_root: '/tmp/sample-repo',
            mirror_path: rawMirrorPath,
            display_mirror_path: displayMirrorPath,
            is_portable: isPortable,
            portability_warning: isPortable ? null : 'Stored outside the repo until ostk is initialized.',
            providers: currentProviders.map((p) => ({ ...p })),
          }
        }
        return { ok: true }
      })

      renderSettings()

      expect(await screen.findByTestId('settings-decisions-active-status')).toHaveTextContent(
        'Decision memory is active'
      )
      await waitFor(() => {
        expect(screen.getByTestId('settings-decisions-portability-warning')).toHaveTextContent(
          'Stored outside the repo until ostk is initialized.'
        )
      })
      expect(screen.getByTestId('settings-decisions-display-path')).toHaveTextContent(
        '~/.youros/decisions/demo-1234abcd/DECISIONS.md'
      )
      expect(screen.getByTestId('settings-decisions-display-path').textContent).not.toContain('/Users/')
      expect(screen.getByText('Your existing AI instructions are preserved.')).toBeInTheDocument()

      // CLAUDE.md is managed linked -> Linked badge + Unlink button
      expect(screen.getByTestId('cli-link-badge-CLAUDE.md')).toHaveTextContent('Linked')
      expect(screen.getByTestId('cli-unlink-btn-CLAUDE.md')).toHaveTextContent('Unlink')
      // AGENTS.md is unlinked -> Link button
      expect(screen.getByTestId('cli-link-btn-AGENTS.md')).toHaveTextContent('Link')
      // GEMINI.md is manually linked -> Linked badge + manual note (no destructive unlink)
      expect(screen.getByTestId('cli-link-badge-GEMINI.md')).toHaveTextContent('Linked')
      expect(screen.getByTestId('cli-manual-note-GEMINI.md')).toHaveTextContent('Linked manually')

      // Click Link on AGENTS.md
      fireEvent.click(screen.getByTestId('cli-link-btn-AGENTS.md'))
      await waitFor(() => {
        expect(mockedApiPost).toHaveBeenCalledWith('/decisions/cli-links', {
          target: 'AGENTS.md',
          action: 'link',
          expected_repo_root: '/tmp/sample-repo',
        })
      })
      expect(await screen.findByTestId('cli-unlink-btn-AGENTS.md')).toBeInTheDocument()

      // Click Unlink on CLAUDE.md
      fireEvent.click(screen.getByTestId('cli-unlink-btn-CLAUDE.md'))
      await waitFor(() => {
        expect(mockedApiPost).toHaveBeenCalledWith('/decisions/cli-links', {
          target: 'CLAUDE.md',
          action: 'unlink',
          expected_repo_root: '/tmp/sample-repo',
        })
      })
      expect(await screen.findByTestId('cli-link-btn-CLAUDE.md')).toBeInTheDocument()

      // Switching active repo triggers live refresh
      displayMirrorPath = '.ostk/DECISIONS.md'
      rawMirrorPath = '.ostk/DECISIONS.md'
      isPortable = true
      const callsBefore = cliLinksCalls
      act(() => {
        window.dispatchEvent(new CustomEvent(ACTIVE_REPO_CHANGED_EVENT))
      })
      await waitFor(() => {
        expect(cliLinksCalls).toBeGreaterThan(callsBefore)
      })
      await waitFor(() => {
        expect(screen.queryByTestId('settings-decisions-portability-warning')).not.toBeInTheDocument()
      })
      expect(screen.getByTestId('settings-decisions-display-path')).toHaveTextContent('.ostk/DECISIONS.md')
    })
  })

  describe('Always-visible Update status bar', () => {
    it('shows all 5 truthful states, remains visible across section switches, and deduplicates concurrent fetches', async () => {
      let resolveStatus!: (val: unknown) => void
      let upgradeCalls = 0
      vi.mocked(api.get).mockImplementation((path: string) => {
        if (path === '/upgrade/status' || path === '/upgrade/status?force=true') {
          upgradeCalls += 1
          return new Promise((resolve) => {
            resolveStatus = resolve
          })
        }
        return Promise.resolve({})
      })

      renderSettings()

      // State 1: Checking for updates... (and concurrent call is deduplicated)
      expect(screen.getByTestId('settings-update-bar')).toBeInTheDocument()
      expect(screen.getByTestId('settings-update-status')).toHaveTextContent('Checking for updates...')
      void fetchUpgradeStatus()
      expect(upgradeCalls).toBe(1)

      // State 2: You're up to date (ONLY when check_status === 'success' and version known)
      await act(async () => {
        resolveStatus({
          youros: {
            current: '5.20.2',
            latest: '5.20.2',
            behind: false,
            mode: 'desktop',
            checked_at: '2027-01-02T16:30:00Z',
            check_status: 'success',
            error: null,
          },
          ostk: { current: '7.7.7', latest: '7.7.7', behind: false },
        })
      })
      expect(screen.getByTestId('settings-update-status')).toHaveTextContent("You're up to date")
      expect(screen.getByTestId('settings-update-bar')).toHaveTextContent('yourOS v5.20.2')

      // Still visible after switching Settings section
      fireEvent.click(screen.getByRole('button', { name: 'Appearance & Alerts' }))
      expect(screen.getByTestId('settings-update-bar')).toBeInTheDocument()

      // Click Check for updates -> calls /upgrade/status?force=true -> State 3: Update available
      fireEvent.click(screen.getByTestId('settings-check-updates-btn'))
      expect(screen.getByTestId('settings-update-status')).toHaveTextContent('Checking for updates...')
      await act(async () => {
        resolveStatus({
          youros: {
            current: '5.20.2',
            latest: '5.20.3',
            behind: true,
            mode: 'desktop',
            download_url: 'https://github.com/torimeyer/youros/releases/download/v5.20.3/yourOS.dmg',
            check_status: 'success',
          },
          ostk: { current: '7.7.7', latest: '7.7.7', behind: false },
        })
      })
      expect(vi.mocked(api.get)).toHaveBeenCalledWith('/upgrade/status?force=true')
      expect(screen.getByTestId('settings-update-status')).toHaveTextContent('Update available (yourOS v5.20.3)')
      fireEvent.click(screen.getByTestId('settings-download-update-btn'))
      expect(mockOpenExternalUrl).toHaveBeenCalledWith(
        'https://github.com/torimeyer/youros/releases/download/v5.20.3/yourOS.dmg'
      )

      // State 4: Couldn't check for updates
      act(() => {
        useUpgradeStatusStore.getState().setStatus({
          youros: {
            current: '5.20.2',
            latest: 'unknown',
            behind: false,
            mode: 'desktop',
            check_status: 'error',
            error: 'GitHub rate limit exceeded',
          },
          ostk: { current: '7.7.7', latest: '7.7.7', behind: false },
        })
      })
      expect(screen.getByTestId('settings-update-status')).toHaveTextContent("Couldn't check for updates")
      expect(screen.getByTestId('settings-update-error-detail')).toHaveTextContent('GitHub rate limit exceeded')

      // State 5: Update status unknown
      act(() => {
        useUpgradeStatusStore.getState().setStatus({
          youros: {
            current: 'unknown',
            latest: 'unknown',
            behind: false,
            mode: 'unknown',
            check_status: 'unknown',
          },
          ostk: { current: '7.7.7', latest: '7.7.7', behind: false },
        })
      })
      expect(screen.getByTestId('settings-update-status')).toHaveTextContent('Update status unknown')
    })

    it('shows Demo Mode up-to-date state (yourOS v5.20.2) instead of Update status unknown when Demo Mode is active', () => {
      enterDemoMode()
      renderSettings()

      expect(screen.getByTestId('settings-update-bar')).toHaveTextContent('yourOS v5.20.2')
      expect(screen.getByTestId('settings-update-status')).toHaveTextContent("You're up to date")
      expect(screen.getByTestId('settings-update-status')).not.toHaveTextContent('Update status unknown')
      expect(screen.getByTestId('settings-check-updates-btn')).toBeDisabled()
    })
  })
})
