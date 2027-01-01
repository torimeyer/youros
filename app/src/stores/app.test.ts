import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { useAppStore, TEAM_MODE_VISIBLE, DEFAULT_FEATURE_TOGGLES, DEFAULT_DASHBOARD_WIDGETS, ENTERPRISE_DASHBOARD_WIDGETS, FIRST_RUN_DASHBOARD_WIDGETS, DEFAULT_CORE_NAV_ORDER, sanitizeCoreNavOrder, readInitialChatOpen, readInitialCoreNavOrder, getDefaultLandingRoute, readInitialDashboardWidgets, readInitialDashboardWidgetSizes, readInitialMobileNavPins, applyFeatureOrder, widgetDefaultSize, DASHBOARD_WIDGET_LABELS, HYDRATION_SETTINGS_TIMEOUT_MS, HYDRATION_RETRY_DELAYS_MS, cancelHydrationRetry, notifySettingsSaveError } from './app'
import { api } from '../lib/api'
import {
  recordSettingsWriteStart,
  recordSettingsWriteSettled,
  resetSettingsWriteBarrier,
} from '../lib/settingsWriteBarrier'
// Mock the api module so no real network calls fire and we can assert
// on what the store wrote to the server.
vi.mock('../lib/api', () => ({
  api: {
    get: vi.fn().mockResolvedValue({}),
    post: vi.fn().mockResolvedValue({}),
    put: vi.fn().mockResolvedValue({}),
    patch: vi.fn().mockResolvedValue({}),
    delete: vi.fn().mockResolvedValue({}),
  },
}))

// Mock the notification store so patchServer failure toasts are observable.
const mockAddPersistentToast = vi.fn()
vi.mock('./notifications', () => ({
  useNotificationStore: {
    getState: () => ({ addPersistentToast: mockAddPersistentToast }),
  },
}))

describe('useAppStore', () => {
  beforeEach(() => {
    // Reset mocks so each test starts with a clean call history
    vi.mocked(api.get).mockReset().mockResolvedValue({})
    vi.mocked(api.patch).mockReset().mockResolvedValue({})
    mockAddPersistentToast.mockReset()
    // Kill any settings-retry timer a previous test's failed hydration
    // left behind so it cannot fire mid-test and mutate the store.
    cancelHydrationRetry()
    // Clear write-barrier state a previous test may have armed (→2777).
    resetSettingsWriteBarrier()
    // Reset store to initial state before each test
    useAppStore.setState({
      onboarded: false,
      chatOpen: false,
      chatWidth: 380,
      isResizing: false,
      osName: 'yourOS',
      darkMode: true,
      accentColor: 'blue',
      defaultChatModel: 'claude',
      tourComplete: false,
      whatsNewLastSeen: '',
      customAgentTemplates: [],
      features: [
        { label: 'Chat', enabled: true },
        { label: 'The Arcade', enabled: true },
        { label: 'Tasks', enabled: true },
        { label: 'Agents', enabled: true },
        { label: 'Activity', enabled: true },
        { label: 'Projects', enabled: true },
        { label: 'Drive', enabled: true },
        { label: 'Calendar', enabled: true },
        { label: 'Gmail', enabled: true },
        { label: 'Slack', enabled: true },
        { label: 'GitHub', enabled: true },
        { label: 'Specs', enabled: true },
        { label: 'Automations', enabled: true },
        { label: 'Cost Tracking', enabled: true },
      ],
      navOrder: [],
    })
    // Clear localStorage between tests so cached values do not leak
    try { localStorage.clear() } catch { /* noop */ }
  })

  it('has correct initial state', () => {
    const state = useAppStore.getState()
    expect(state.chatOpen).toBe(false)
    expect(state.osName).toBe('yourOS')
    expect(state.darkMode).toBe(true)
    expect(state.accentColor).toBe('blue')
    expect(state.features).toHaveLength(14)
  })

  it('readInitialChatOpen defaults to false when localStorage has no saved preference', () => {
    localStorage.removeItem('myos-chat-open')
    expect(readInitialChatOpen()).toBe(false)
  })

  it('readInitialChatOpen respects saved myos-chat-open preference', () => {
    localStorage.setItem('myos-chat-open', 'true')
    expect(readInitialChatOpen()).toBe(true)
    localStorage.setItem('myos-chat-open', 'false')
    expect(readInitialChatOpen()).toBe(false)
  })

  it('toggleChat flips chatOpen from true to false and persists to localStorage', () => {
    useAppStore.setState({ chatOpen: true })
    expect(useAppStore.getState().chatOpen).toBe(true)
    useAppStore.getState().toggleChat()
    expect(useAppStore.getState().chatOpen).toBe(false)
    expect(localStorage.getItem('myos-chat-open')).toBe('false')
  })

  it('toggleChat flips chatOpen from false to true and persists to localStorage', () => {
    useAppStore.setState({ chatOpen: false })
    useAppStore.getState().toggleChat()
    expect(useAppStore.getState().chatOpen).toBe(true)
    expect(localStorage.getItem('myos-chat-open')).toBe('true')
  })

  it('setChatOpen updates state and persists to localStorage', () => {
    useAppStore.getState().setChatOpen(true)
    expect(useAppStore.getState().chatOpen).toBe(true)
    expect(localStorage.getItem('myos-chat-open')).toBe('true')
    useAppStore.getState().setChatOpen(false)
    expect(useAppStore.getState().chatOpen).toBe(false)
    expect(localStorage.getItem('myos-chat-open')).toBe('false')
  })

  it('toggleChat called twice returns to original state', () => {
    const original = useAppStore.getState().chatOpen
    useAppStore.getState().toggleChat()
    useAppStore.getState().toggleChat()
    expect(useAppStore.getState().chatOpen).toBe(original)
  })

  it('setOsName updates osName', () => {
    useAppStore.getState().setOsName('MyCustomOS')
    expect(useAppStore.getState().osName).toBe('MyCustomOS')
  })

  it('setOsName can set to empty string', () => {
    useAppStore.getState().setOsName('')
    expect(useAppStore.getState().osName).toBe('')
  })

  it('toggleDarkMode flips darkMode from true to false', () => {
    expect(useAppStore.getState().darkMode).toBe(true)
    useAppStore.getState().toggleDarkMode()
    expect(useAppStore.getState().darkMode).toBe(false)
  })

  it('toggleDarkMode flips darkMode from false to true', () => {
    useAppStore.setState({ darkMode: false })
    useAppStore.getState().toggleDarkMode()
    expect(useAppStore.getState().darkMode).toBe(true)
  })

  it('setChatWidth updates chatWidth', () => {
    useAppStore.getState().setChatWidth(500)
    expect(useAppStore.getState().chatWidth).toBe(500)
  })

  it('setChatWidth clamps to min 280', () => {
    useAppStore.getState().setChatWidth(100)
    expect(useAppStore.getState().chatWidth).toBe(280)
  })

  it('setChatWidth clamps to viewport minus sidebar reserve', () => {
    // Max width leaves room for the sidebar plus a sliver of main content
    // so nothing ever gets hidden behind the chat.
    const ceiling = window.innerWidth - 320
    useAppStore.getState().setChatWidth(99999)
    expect(useAppStore.getState().chatWidth).toBe(ceiling)
  })

  it('setChatWidth writes the new width to localStorage', () => {
    useAppStore.getState().setChatWidth(612)
    expect(localStorage.getItem('myos-chat-width')).toBe('612')
  })

  it('setChatWidth writes the clamped value to localStorage when over max', () => {
    useAppStore.getState().setChatWidth(99999)
    const ceiling = window.innerWidth - 320
    expect(localStorage.getItem('myos-chat-width')).toBe(String(ceiling))
  })

  it('setIsResizing updates isResizing', () => {
    expect(useAppStore.getState().isResizing).toBe(false)
    useAppStore.getState().setIsResizing(true)
    expect(useAppStore.getState().isResizing).toBe(true)
    useAppStore.getState().setIsResizing(false)
    expect(useAppStore.getState().isResizing).toBe(false)
  })

  it('state changes are independent of each other', () => {
    useAppStore.getState().toggleChat()
    useAppStore.getState().setOsName('NewOS')
    useAppStore.getState().toggleDarkMode()

    const state = useAppStore.getState()
    expect(state.chatOpen).toBe(true)
    expect(state.osName).toBe('NewOS')
    expect(state.darkMode).toBe(false)
  })

  it('setAccentColor updates accentColor', () => {
    useAppStore.getState().setAccentColor('pink')
    expect(useAppStore.getState().accentColor).toBe('pink')
  })

  it('setAccentColor can be set to any valid color', () => {
    const colors = ['blue', 'pink', 'purple', 'cyan', 'orange'] as const
    for (const color of colors) {
      useAppStore.getState().setAccentColor(color)
      expect(useAppStore.getState().accentColor).toBe(color)
    }
  })

  it('setFeatures updates features array', () => {
    const newFeatures = [
      { label: 'Chat', enabled: false },
      { label: 'Tasks', enabled: false },
    ]
    useAppStore.getState().setFeatures(newFeatures)
    expect(useAppStore.getState().features).toEqual(newFeatures)
  })

  it('isFeatureEnabled returns true for enabled features', () => {
    expect(useAppStore.getState().isFeatureEnabled('Chat')).toBe(true)
    expect(useAppStore.getState().isFeatureEnabled('Tasks')).toBe(true)
  })

  it('isFeatureEnabled returns false for disabled features', () => {
    // Explicitly disable a feature, then confirm the getter reflects it.
    const updated = useAppStore.getState().features.map((f) =>
      f.label === 'Automations' ? { ...f, enabled: false } : f
    )
    useAppStore.getState().setFeatures(updated)
    expect(useAppStore.getState().isFeatureEnabled('Automations')).toBe(false)
  })

  it('isFeatureEnabled returns true for unknown features', () => {
    expect(useAppStore.getState().isFeatureEnabled('Unknown')).toBe(true)
  })

  describe('navOrder persistence (nav drag order decoupled from feature toggles)', () => {
    it('store has navOrder array and setNavOrder action', () => {
      const state = useAppStore.getState()
      expect(Array.isArray(state.navOrder)).toBe(true)
      expect(typeof state.setNavOrder).toBe('function')
    })

    it('setNavOrder updates the navOrder array', () => {
      useAppStore.getState().setNavOrder(['iMessage', 'Gmail', 'Slack'])
      expect(useAppStore.getState().navOrder).toEqual(['iMessage', 'Gmail', 'Slack'])
    })

    it('setNavOrder persists to localStorage so order survives a reload', () => {
      useAppStore.getState().setNavOrder(['iMessage', 'ostk', 'Jira'])
      const stored = localStorage.getItem('myos-nav-order')
      expect(stored).not.toBeNull()
      const parsed = JSON.parse(stored!)
      expect(parsed).toContain('iMessage')
      expect(parsed).toContain('ostk')
      expect(parsed).toContain('Jira')
    })

    it('setNavOrder for unregistered featureLabel (iMessage) does not add phantom entries to features', () => {
      const featuresBefore = useAppStore.getState().features.map((f) => f.label)
      useAppStore.getState().setNavOrder(['iMessage', 'ostk', 'Jira', 'Confluence'])
      const featuresAfter = useAppStore.getState().features.map((f) => f.label)
      expect(featuresAfter).toEqual(featuresBefore)
    })

    it('setNavOrder for a registry-backed item (Gmail) still persists correctly', () => {
      useAppStore.getState().setNavOrder(['Drive', 'Gmail', 'Calendar'])
      expect(useAppStore.getState().navOrder).toContain('Gmail')
      const stored = JSON.parse(localStorage.getItem('myos-nav-order')!)
      expect(stored).toContain('Gmail')
    })
  })

  it('toggling a feature updates isFeatureEnabled', () => {
    // All features default to true now, so first confirm it is on.
    expect(useAppStore.getState().isFeatureEnabled('Automations')).toBe(true)
    const disabled = useAppStore.getState().features.map((f) =>
      f.label === 'Automations' ? { ...f, enabled: false } : f
    )
    useAppStore.getState().setFeatures(disabled)
    expect(useAppStore.getState().isFeatureEnabled('Automations')).toBe(false)
    const reEnabled = useAppStore.getState().features.map((f) =>
      f.label === 'Automations' ? { ...f, enabled: true } : f
    )
    useAppStore.getState().setFeatures(reEnabled)
    expect(useAppStore.getState().isFeatureEnabled('Automations')).toBe(true)
  })

  describe('defaultChatModel', () => {
    it('defaults to claude', () => {
      expect(useAppStore.getState().defaultChatModel).toBe('claude')
    })

    it('setDefaultChatModel updates the value to gemini', () => {
      useAppStore.getState().setDefaultChatModel('gemini')
      expect(useAppStore.getState().defaultChatModel).toBe('gemini')
    })

    it('setDefaultChatModel updates the value back to claude', () => {
      useAppStore.getState().setDefaultChatModel('gemini')
      useAppStore.getState().setDefaultChatModel('claude')
      expect(useAppStore.getState().defaultChatModel).toBe('claude')
    })

    it('changing defaultChatModel does not affect other state', () => {
      useAppStore.getState().setDefaultChatModel('gemini')
      const state = useAppStore.getState()
      expect(state.defaultChatModel).toBe('gemini')
      expect(state.osName).toBe('yourOS')
      expect(state.darkMode).toBe(true)
      expect(state.chatOpen).toBe(false)
    })
  })

  // ---- Server side persistence ----
  // These tests lock in the fix where the server is the source of truth
  // for user state, not localStorage. Every setter should write to the
  // server and hydrateFromServer should pull the latest values on boot.
  describe('server persistence', () => {
    it('setOnboarded writes to the server via api.patch', () => {
      useAppStore.getState().setOnboarded(true)
      expect(useAppStore.getState().onboarded).toBe(true)
      expect(api.patch).toHaveBeenCalledWith('/settings', { onboarded: true })
    })

    it('toggleDarkMode writes to the server', () => {
      // darkMode starts at true, toggling makes it false
      useAppStore.getState().toggleDarkMode()
      expect(useAppStore.getState().darkMode).toBe(false)
      expect(api.patch).toHaveBeenCalledWith('/settings', { dark_mode: false })
    })

    it('setOsName writes to the server', () => {
      useAppStore.getState().setOsName('TorisOS')
      expect(useAppStore.getState().osName).toBe('TorisOS')
      expect(api.patch).toHaveBeenCalledWith('/settings', { os_name: 'TorisOS' })
    })

    it('setAccentColor writes to the server', () => {
      useAppStore.getState().setAccentColor('pink')
      expect(api.patch).toHaveBeenCalledWith('/settings', { accent_color: 'pink' })
    })

    it('setDefaultChatModel writes to the server with the @ prefix', () => {
      useAppStore.getState().setDefaultChatModel('gemini')
      expect(api.patch).toHaveBeenCalledWith('/settings', { default_model: '@gemini' })
    })

    it('hideFeature turns one feature off and writes the whole features list to the server', () => {
      useAppStore.setState({
        features: [
          { label: 'Tasks', enabled: true },
          { label: 'Gmail', enabled: true },
        ],
      })
      useAppStore.getState().hideFeature('Gmail')
      expect(useAppStore.getState().features).toEqual([
        { label: 'Tasks', enabled: true },
        { label: 'Gmail', enabled: false },
      ])
      expect(api.patch).toHaveBeenCalledWith('/settings', {
        features: { Tasks: true, Gmail: false },
      })
    })

    it('hideFeature appends a disabled entry when the label has no entry yet (→2885)', () => {
      // The user's exact bug: Portfolio is a nav item but had no feature
      // entry, so hiding it mapped over the list and changed nothing.
      useAppStore.setState({
        features: [{ label: 'Tasks', enabled: true }],
      })
      useAppStore.getState().hideFeature('Portfolio')
      expect(useAppStore.getState().features).toEqual([
        { label: 'Tasks', enabled: true },
        { label: 'Portfolio', enabled: false },
      ])
      expect(api.patch).toHaveBeenCalledWith('/settings', {
        features: { Tasks: true, Portfolio: false },
      })
    })

    it('showFeature turns a hidden feature back on and writes the whole features list to the server (→2886)', () => {
      useAppStore.setState({
        features: [
          { label: 'Tasks', enabled: true },
          { label: 'Portfolio', enabled: false },
        ],
      })
      useAppStore.getState().showFeature('Portfolio')
      expect(useAppStore.getState().features).toEqual([
        { label: 'Tasks', enabled: true },
        { label: 'Portfolio', enabled: true },
      ])
      expect(api.patch).toHaveBeenCalledWith('/settings', {
        features: { Tasks: true, Portfolio: true },
      })
    })

    it('showFeature appends an enabled entry when the label has no entry yet (→2886)', () => {
      useAppStore.setState({
        features: [{ label: 'Tasks', enabled: true }],
      })
      useAppStore.getState().showFeature('Gmail')
      expect(useAppStore.getState().features).toEqual([
        { label: 'Tasks', enabled: true },
        { label: 'Gmail', enabled: true },
      ])
      expect(api.patch).toHaveBeenCalledWith('/settings', {
        features: { Tasks: true, Gmail: true },
      })
    })

    it('setTourComplete writes to the server', () => {
      useAppStore.getState().setTourComplete(true)
      expect(useAppStore.getState().tourComplete).toBe(true)
      expect(api.patch).toHaveBeenCalledWith('/settings', { tour_complete: true })
    })

    it('setWhatsNewLastSeen writes to the server', () => {
      useAppStore.getState().setWhatsNewLastSeen('2026-04-06')
      expect(useAppStore.getState().whatsNewLastSeen).toBe('2026-04-06')
      expect(api.patch).toHaveBeenCalledWith('/settings', { whats_new_last_seen: '2026-04-06' })
    })

    it('setCustomAgentTemplates writes to the server', () => {
      const templates = [
        { name: 'Helper', description: 'Does things', icon: 'star', model: 'sonnet', budget: 2 },
      ]
      useAppStore.getState().setCustomAgentTemplates(templates)
      expect(useAppStore.getState().customAgentTemplates).toEqual(templates)
      expect(api.patch).toHaveBeenCalledWith('/settings', { custom_agent_templates: templates })
    })

    it('patchServer shows a toast when the API call fails (→2777)', async () => {
      vi.mocked(api.patch).mockRejectedValueOnce(new Error('network error'))
      useAppStore.getState().setOsName('ToriOS')
      // Flush the microtask queue so the catch handler fires
      await new Promise<void>((resolve) => setTimeout(resolve, 0))
      expect(mockAddPersistentToast).toHaveBeenCalledWith(
        expect.objectContaining({ title: "Couldn't save" })
      )
    })
  })

  describe('hydrateFromServer', () => {
    it('overwrites store values with server values when present', async () => {
      vi.mocked(api.get).mockResolvedValueOnce({
        onboarded: true,
        os_name: 'ServerOS',
        dark_mode: false,
        accent_color: 'purple',
        default_model: '@gemini',
      })

      await useAppStore.getState().hydrateFromServer()

      const state = useAppStore.getState()
      expect(state.onboarded).toBe(true)
      expect(state.osName).toBe('ServerOS')
      expect(state.darkMode).toBe(false)
      expect(state.accentColor).toBe('purple')
      expect(state.defaultChatModel).toBe('gemini')
    })

    it('translates server @claude model format to plain claude', async () => {
      vi.mocked(api.get).mockResolvedValueOnce({ default_model: '@claude' })
      await useAppStore.getState().hydrateFromServer()
      expect(useAppStore.getState().defaultChatModel).toBe('claude')
    })

    it('keeps localStorage value when server is silent and writes it back', async () => {
      // Simulate a user who onboarded before settings were server backed.
      // localStorage says onboarded, server file is silent on the field.
      useAppStore.setState({ onboarded: true })
      vi.mocked(api.get).mockResolvedValueOnce({
        os_name: 'ServerOS',
        dark_mode: true,
      })

      await useAppStore.getState().hydrateFromServer()

      const state = useAppStore.getState()
      // Local onboarded value is preserved
      expect(state.onboarded).toBe(true)
      // Server side os_name still wins
      expect(state.osName).toBe('ServerOS')
      // And we wrote the migration back to the server
      expect(api.patch).toHaveBeenCalledWith(
        '/settings',
        expect.objectContaining({ onboarded: true }),
      )
    })

    // →2777: on a busy backend the settings reply (or a →2687 retry) can
    // land seconds after the user already renamed their OS. Applying that
    // stale reply reverts the input, and the next blur/Enter save then
    // faithfully writes the reverted name to disk: "OS name did not
    // persist" in the browser pre-release check.
    it('a late settings reply never overwrites an os_name edited while it was in flight (→2777)', async () => {
      try {
        let resolveSettings: (v: unknown) => void = () => {}
        vi.mocked(api.get).mockImplementationOnce(
          () => new Promise((r) => { resolveSettings = r })
        )

        const hydration = useAppStore.getState().hydrateFromServer()
        // The user renames their OS while GET /settings is still in flight.
        useAppStore.getState().setOsName('freshOS')
        resolveSettings({ onboarded: true, os_name: 'staleOS' })
        await hydration

        // The typed name wins, in the store and on the wire.
        expect(useAppStore.getState().osName).toBe('freshOS')
        const staleEchoes = vi.mocked(api.patch).mock.calls.filter(
          ([, body]) => (body as { os_name?: string })?.os_name === 'staleOS'
        )
        expect(staleEchoes).toHaveLength(0)
      } finally {
        // →2687 pattern: never leave a hydration retry timer armed past the
        // end of the test. The retry chain re-arms itself forever with real
        // timers, so a leaked one fires during later tests and steals their
        // queued mock responses.
        cancelHydrationRetry()
      }
    })

    // →2777 fix #4: the snapshot guard above only catches an edit made
    // while the reply was in flight. The browser pre-release check kept
    // failing the other way around: a hydration RETRY (armed by a slow
    // backend, →2687) starts a fresh GET just after the user typed a new
    // name, the GET is answered from the server's pre-save state while
    // the save is still on the wire, and because the name did not change
    // during THIS request the snapshot matches and the stale reply is
    // applied. The write barrier closes that side of the race.
    it('a hydration reply never overwrites an os_name whose save is still on the wire (→2777)', async () => {
      recordSettingsWriteStart(['os_name'])
      try {
        useAppStore.setState({ osName: 'freshly-typed' })
        vi.mocked(api.get).mockResolvedValueOnce({ onboarded: true, os_name: 'staleOS' })

        await useAppStore.getState().hydrateFromServer()

        expect(useAppStore.getState().osName).toBe('freshly-typed')
      } finally {
        recordSettingsWriteSettled(['os_name'])
        cancelHydrationRetry()
      }
    })

    it('a hydration reply from before a save confirmed mid-flight does not roll the name back (→2777)', async () => {
      try {
        useAppStore.setState({ osName: 'freshly-typed' })
        let resolveSettings: (v: unknown) => void = () => {}
        vi.mocked(api.get).mockImplementationOnce(
          () => new Promise((r) => { resolveSettings = r })
        )

        const hydration = useAppStore.getState().hydrateFromServer()
        // The save both starts and is confirmed while the GET is in
        // flight: the GET's reply was read from the world before it.
        recordSettingsWriteStart(['os_name'])
        recordSettingsWriteSettled(['os_name'])
        resolveSettings({ onboarded: true, os_name: 'staleOS' })
        await hydration

        expect(useAppStore.getState().osName).toBe('freshly-typed')
      } finally {
        cancelHydrationRetry()
      }
    })

    it('does not overwrite local values when the server fetch fails', async () => {
      useAppStore.setState({ onboarded: true, osName: 'LocalOS' })
      vi.mocked(api.get).mockRejectedValueOnce(new Error('network down'))

      await useAppStore.getState().hydrateFromServer()

      const state = useAppStore.getState()
      expect(state.onboarded).toBe(true)
      expect(state.osName).toBe('LocalOS')
      // The failed fetch above armed a real 2s self-re-arming retry timer.
      // Cancel it here instead of relying on the next test's beforeEach:
      // on a slow machine the timer fires first, calls hydrateFromServer,
      // and consumes mock responses queued for whichever test is running.
      cancelHydrationRetry()
    })

    it('treats null server values as silent and falls back to local', async () => {
      useAppStore.setState({ onboarded: true })
      vi.mocked(api.get).mockResolvedValueOnce({
        onboarded: null,
        os_name: 'ServerOS',
      })

      await useAppStore.getState().hydrateFromServer()

      expect(useAppStore.getState().onboarded).toBe(true)
      expect(useAppStore.getState().osName).toBe('ServerOS')
    })

    it('hydrates tour_complete, whats_new_last_seen, and custom_agent_templates', async () => {
      const templates = [
        { name: 'Reviewer', description: 'Reviews code', icon: 'code', model: 'sonnet', budget: 1.5 },
      ]
      vi.mocked(api.get).mockResolvedValueOnce({
        tour_complete: true,
        whats_new_last_seen: '2026-04-05',
        custom_agent_templates: templates,
      })

      await useAppStore.getState().hydrateFromServer()

      const state = useAppStore.getState()
      expect(state.tourComplete).toBe(true)
      expect(state.whatsNewLastSeen).toBe('2026-04-05')
      expect(state.customAgentTemplates).toEqual(templates)
    })

    it('backfills local custom templates when server is silent', async () => {
      const templates = [
        { name: 'Drafter', description: 'Drafts emails', icon: 'mail', model: 'sonnet', budget: 2 },
      ]
      useAppStore.setState({ customAgentTemplates: templates })
      vi.mocked(api.get).mockResolvedValueOnce({})

      await useAppStore.getState().hydrateFromServer()

      // Local templates are preserved, and we wrote them back to the server.
      expect(useAppStore.getState().customAgentTemplates).toEqual(templates)
      expect(api.patch).toHaveBeenCalledWith(
        '/settings',
        expect.objectContaining({ custom_agent_templates: templates }),
      )
    })

    it('keeps server feature keys that have no client entry instead of dropping them (→2885)', async () => {
      // A hide saved for a feature this client list does not know about
      // must still apply after a reload, not silently un-hide.
      useAppStore.setState({ features: [{ label: 'Tasks', enabled: true }] })
      vi.mocked(api.get).mockResolvedValueOnce({ features: { Tasks: true, Portfolio: false } })

      await useAppStore.getState().hydrateFromServer()

      expect(useAppStore.getState().features).toContainEqual({ label: 'Portfolio', enabled: false })
      const tasks = useAppStore.getState().features.find((f) => f.label === 'Tasks')
      expect(tasks?.enabled).toBe(true)
    })

    // →2778: write-barrier protection extended to all user-editable settings fields

    it('a hydration reply never overwrites accent_color whose save is still on the wire (→2778)', async () => {
      recordSettingsWriteStart(['accent_color'])
      try {
        useAppStore.setState({ accentColor: 'orange' })
        vi.mocked(api.get).mockResolvedValueOnce({ onboarded: true, accent_color: 'blue' })
        await useAppStore.getState().hydrateFromServer()
        expect(useAppStore.getState().accentColor).toBe('orange')
      } finally {
        recordSettingsWriteSettled(['accent_color'])
        cancelHydrationRetry()
      }
    })

    it('a hydration reply never overwrites dark_mode whose save is still on the wire (→2778)', async () => {
      recordSettingsWriteStart(['dark_mode'])
      try {
        useAppStore.setState({ darkMode: false })
        vi.mocked(api.get).mockResolvedValueOnce({ onboarded: true, dark_mode: true })
        await useAppStore.getState().hydrateFromServer()
        expect(useAppStore.getState().darkMode).toBe(false)
      } finally {
        recordSettingsWriteSettled(['dark_mode'])
        cancelHydrationRetry()
      }
    })

    it('a hydration reply never overwrites default_model whose save is still on the wire (→2778)', async () => {
      recordSettingsWriteStart(['default_model'])
      try {
        useAppStore.setState({ defaultChatModel: 'gemini' })
        vi.mocked(api.get).mockResolvedValueOnce({ onboarded: true, default_model: '@claude' })
        await useAppStore.getState().hydrateFromServer()
        expect(useAppStore.getState().defaultChatModel).toBe('gemini')
      } finally {
        recordSettingsWriteSettled(['default_model'])
        cancelHydrationRetry()
      }
    })

    it('a hydration reply never overwrites instance_name whose save is still on the wire (→2778)', async () => {
      recordSettingsWriteStart(['instance_name'])
      try {
        useAppStore.setState({ instanceName: 'my-laptop' })
        vi.mocked(api.get).mockResolvedValueOnce({ onboarded: true, instance_name: 'stale-name' })
        await useAppStore.getState().hydrateFromServer()
        expect(useAppStore.getState().instanceName).toBe('my-laptop')
      } finally {
        recordSettingsWriteSettled(['instance_name'])
        cancelHydrationRetry()
      }
    })

    it('a hydration reply never overwrites side_by_side_enabled whose save is still on the wire (→2778)', async () => {
      recordSettingsWriteStart(['side_by_side_enabled'])
      try {
        useAppStore.setState({ sideBySideEnabled: true })
        vi.mocked(api.get).mockResolvedValueOnce({ onboarded: true, side_by_side_enabled: false })
        await useAppStore.getState().hydrateFromServer()
        expect(useAppStore.getState().sideBySideEnabled).toBe(true)
      } finally {
        recordSettingsWriteSettled(['side_by_side_enabled'])
        cancelHydrationRetry()
      }
    })

    it('a hydration reply never overwrites an appearance field whose save is still on the wire (→2778)', async () => {
      recordSettingsWriteStart(['compact_mode'])
      try {
        useAppStore.setState({ compactMode: true })
        vi.mocked(api.get).mockResolvedValueOnce({ onboarded: true, compact_mode: false })
        await useAppStore.getState().hydrateFromServer()
        expect(useAppStore.getState().compactMode).toBe(true)
      } finally {
        recordSettingsWriteSettled(['compact_mode'])
        cancelHydrationRetry()
      }
    })

    it('hydrates show_budget_caps from server, backfills non-default true, and honors the write barrier', async () => {
      useAppStore.setState({ showBudgetCaps: false })
      vi.mocked(api.get).mockResolvedValueOnce({ onboarded: true, show_budget_caps: true })
      await useAppStore.getState().hydrateFromServer()
      expect(useAppStore.getState().showBudgetCaps).toBe(true)
      expect(localStorage.getItem('myos-show-budget-caps')).toBe('true')

      // Backfills when local is true and server omits show_budget_caps
      vi.mocked(api.patch).mockClear()
      vi.mocked(api.get).mockResolvedValueOnce({ onboarded: true })
      await useAppStore.getState().hydrateFromServer()
      expect(api.patch).toHaveBeenCalledWith(
        '/settings',
        expect.objectContaining({ show_budget_caps: true }),
      )

      // Honors write barrier when show_budget_caps save is in flight
      recordSettingsWriteStart(['show_budget_caps'])
      try {
        useAppStore.setState({ showBudgetCaps: true })
        vi.mocked(api.get).mockResolvedValueOnce({ onboarded: true, show_budget_caps: false })
        await useAppStore.getState().hydrateFromServer()
        expect(useAppStore.getState().showBudgetCaps).toBe(true)
      } finally {
        recordSettingsWriteSettled(['show_budget_caps'])
        cancelHydrationRetry()
      }
    })

    it('honors the write barrier across all remaining hydrated settings fields', async () => {
      const guardedKeys = [
        'onboarded',
        'instance_mode',
        'tour_complete',
        'active_repo_path',
        'whats_new_last_seen',
        'gmail_unread_at_top',
        'agents_last_viewed',
        'custom_agent_templates',
        'dashboard_widgets',
        'dashboard_widget_sizes',
        'features',
      ]
      recordSettingsWriteStart(guardedKeys)
      try {
        const localTemplates = [
          { name: 'Fresh', description: 'Local', icon: 'bolt', model: 'sonnet', budget: 1 },
        ]
        useAppStore.setState({
          onboarded: true,
          instanceMode: 'personal',
          tourComplete: true,
          activeRepoPath: '/Users/dev/fresh-repo',
          whatsNewLastSeen: '2026-12-25',
          gmailUnreadAtTop: false,
          agentsLastViewed: '2026-12-25T10:00:00Z',
          customAgentTemplates: localTemplates,
          dashboardWidgets: ['briefing'],
          dashboardWidgetSizes: { briefing: 'full' },
          features: [{ label: 'Tasks', enabled: false }],
        })
        vi.mocked(api.get).mockResolvedValueOnce({
          onboarded: false,
          instance_mode: 'team',
          tour_complete: false,
          active_repo_path: '/Users/dev/stale-repo',
          whats_new_last_seen: '2026-01-01',
          gmail_unread_at_top: true,
          agents_last_viewed: '2026-01-01T00:00:00Z',
          custom_agent_templates: [],
          dashboard_widgets: ['briefing', 'recent_specs'],
          dashboard_widget_sizes: { briefing: 'half' },
          features: { Tasks: true },
        })

        await useAppStore.getState().hydrateFromServer()

        const s = useAppStore.getState()
        expect(s.onboarded).toBe(true)
        expect(s.tourComplete).toBe(true)
        expect(s.activeRepoPath).toBe('/Users/dev/fresh-repo')
        expect(s.whatsNewLastSeen).toBe('2026-12-25')
        expect(s.gmailUnreadAtTop).toBe(false)
        expect(s.agentsLastViewed).toBe('2026-12-25T10:00:00Z')
        expect(s.customAgentTemplates).toEqual(localTemplates)
        expect(s.dashboardWidgets).toEqual(['briefing'])
        expect(s.dashboardWidgetSizes).toEqual({ briefing: 'full' })
        expect(s.features).toEqual([{ label: 'Tasks', enabled: false }])
      } finally {
        recordSettingsWriteSettled(guardedKeys)
        cancelHydrationRetry()
      }
    })

    it('exports notifySettingsSaveError helper that dispatches the persistent save error toast', () => {
      notifySettingsSaveError()
      expect(mockAddPersistentToast).toHaveBeenCalledWith(
        expect.objectContaining({
          type: 'error',
          title: "Couldn't save",
        }),
      )
    })
  })
})

// Bug 1: team mode must never leak through when TEAM_MODE_VISIBLE = false

describe('useAppStore: team mode gate (TEAM_MODE_VISIBLE=false)', () => {
  beforeEach(() => {
    vi.mocked(api.get).mockReset().mockResolvedValue({})
    vi.mocked(api.patch).mockReset().mockResolvedValue({})
    cancelHydrationRetry()
    useAppStore.setState({ instanceMode: 'personal', orgName: '' })
    try { localStorage.clear() } catch { /* noop */ }
  })

  it('TEAM_MODE_VISIBLE is false in this build', () => {
    expect(TEAM_MODE_VISIBLE).toBe(false)
  })

  it('setInstanceMode("team") is a no-op when TEAM_MODE_VISIBLE=false', () => {
    useAppStore.setState({ instanceMode: 'personal' })
    useAppStore.getState().setInstanceMode('team')
    expect(useAppStore.getState().instanceMode).toBe('personal')
  })

  it('setInstanceMode("team") does not patch the server when TEAM_MODE_VISIBLE=false', () => {
    useAppStore.setState({ instanceMode: 'personal' })
    useAppStore.getState().setInstanceMode('team')
    expect(api.patch).not.toHaveBeenCalled()
  })

  it('setInstanceMode("personal") still works when TEAM_MODE_VISIBLE=false', () => {
    useAppStore.setState({ instanceMode: 'personal' })
    useAppStore.getState().setInstanceMode('personal')
    expect(useAppStore.getState().instanceMode).toBe('personal')
  })

  it('hydrateFromServer forces instanceMode to personal when server has team and flag is off', async () => {
    vi.mocked(api.get).mockResolvedValueOnce({ instance_mode: 'team', onboarded: true })
    await useAppStore.getState().hydrateFromServer()
    expect(useAppStore.getState().instanceMode).toBe('personal')
  })

  it('displayOsName returns osName even when orgName is set and server had team mode', async () => {
    useAppStore.setState({ osName: 'yourOS', orgName: 'Acme', instanceMode: 'personal' })
    // Simulate stale server returning team mode: hydration should neutralise it
    vi.mocked(api.get).mockResolvedValueOnce({ instance_mode: 'team', onboarded: true })
    await useAppStore.getState().hydrateFromServer()
    expect(useAppStore.getState().displayOsName()).toBe('yourOS')
  })

  it('enterprise auto-migration does not switch to team when TEAM_MODE_VISIBLE=false', async () => {
    useAppStore.setState({ instanceMode: 'personal' })
    vi.mocked(api.get)
      .mockResolvedValueOnce({ onboarded: true, enterprise_enabled: true })  // /settings
      .mockResolvedValueOnce({ authenticated: true, enterprise: true, email: 'a@b.com', role: 'member' })  // /enterprise/me
      .mockResolvedValueOnce({ org: { name: 'Acme' } })  // /enterprise
    await useAppStore.getState().hydrateFromServer()
    expect(useAppStore.getState().instanceMode).toBe('personal')
  })

  it('hydrated is set to true before enterprise fetch resolves', async () => {
    let resolveEnterprise!: (v: unknown) => void
    const enterprisePromise = new Promise((res) => { resolveEnterprise = res })

    vi.mocked(api.get)
      .mockResolvedValueOnce({ onboarded: true, enterprise_enabled: true })  // /settings: resolves immediately
      .mockResolvedValueOnce({ authenticated: true, enterprise: true, email: 'a@b.com', role: 'member' })  // /enterprise/me: resolves immediately
      .mockReturnValueOnce(enterprisePromise as Promise<unknown>)  // /enterprise: deferred

    const hydrationPromise = useAppStore.getState().hydrateFromServer()

    // Flush microtasks up to the await on /enterprise/me
    await new Promise((res) => setTimeout(res, 0))

    // hydrated must be true even though /enterprise is still pending
    expect(useAppStore.getState().hydrated).toBe(true)

    // Unblock enterprise and let hydration finish cleanly
    resolveEnterprise({ org: { name: 'Acme' } })
    await hydrationPromise
  })

  it('settings timeout causes fast fallback with hydrated=true within timeout window', async () => {
    const settingsError = Object.assign(new Error('timeout'), { name: 'AbortError' })
    vi.mocked(api.get).mockRejectedValueOnce(settingsError)

    await useAppStore.getState().hydrateFromServer()

    // Must resolve quickly (fallback path), not hang for REQUEST_TIMEOUT_MS
    expect(useAppStore.getState().hydrated).toBe(true)
  })

  it('enterprise/me timeout leaves hydrated=true and enterpriseUser=null', async () => {
    const enterpriseError = Object.assign(new Error('timeout'), { name: 'AbortError' })
    vi.mocked(api.get)
      .mockResolvedValueOnce({ onboarded: true, enterprise_enabled: true })  // /settings
      .mockRejectedValueOnce(enterpriseError)       // /enterprise/me

    await useAppStore.getState().hydrateFromServer()

    expect(useAppStore.getState().hydrated).toBe(true)
    expect(useAppStore.getState().enterpriseUser).toBeNull()
  })

  it('settings fetch is called with HYDRATION_SETTINGS_TIMEOUT_MS option', async () => {
    vi.mocked(api.get).mockResolvedValue({})
    await useAppStore.getState().hydrateFromServer()

    expect(vi.mocked(api.get)).toHaveBeenCalledWith(
      '/settings',
      expect.objectContaining({ timeoutMs: HYDRATION_SETTINGS_TIMEOUT_MS }),
    )
  })

  it('skips /enterprise/me and /enterprise probes in solo Work mode when TEAM_MODE_VISIBLE is false', async () => {
    vi.mocked(api.get).mockResolvedValueOnce({ onboarded: true, enterprise_enabled: true })

    await useAppStore.getState().hydrateFromServer()

    const calledUrls = vi.mocked(api.get).mock.calls.map((c) => c[0])
    expect(calledUrls).not.toContain('/enterprise/me')
    expect(calledUrls).not.toContain('/enterprise')
    expect(useAppStore.getState().enterpriseUser).toBeNull()
  })

  it('skips /enterprise/me fetch completely in Core mode when enterprise_enabled is false', async () => {
    vi.mocked(api.get).mockResolvedValueOnce({ onboarded: true, enterprise_enabled: false })
    await useAppStore.getState().hydrateFromServer()
    const calledUrls = vi.mocked(api.get).mock.calls.map((c) => c[0])
    expect(calledUrls).not.toContain('/enterprise/me')
  })
})

// →2687: a slow or failed first settings fetch must not trap an already
// set up user behind the welcome wizard. The store keeps asking the server
// in the background and applies the answer whenever it lands.
describe('hydration retry after a failed settings fetch (→2687)', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.mocked(api.get).mockReset()
    vi.mocked(api.patch).mockReset().mockResolvedValue({})
    cancelHydrationRetry()
    useAppStore.setState({ hydrated: false, onboarded: false })
    try { localStorage.clear() } catch { /* noop */ }
  })

  afterEach(() => {
    cancelHydrationRetry()
    vi.useRealTimers()
  })

  const settingsCalls = () =>
    vi.mocked(api.get).mock.calls.filter((c) => c[0] === '/settings').length

  it('dismisses the wizard when a late retry answer says onboarded=true', async () => {
    vi.mocked(api.get)
      .mockRejectedValueOnce(new Error('timeout'))   // first /settings attempt
      .mockResolvedValueOnce({ onboarded: true })    // background retry
      .mockResolvedValue({ authenticated: false })   // /enterprise/me and later calls

    await useAppStore.getState().hydrateFromServer()

    // First attempt failed: the app falls back to localStorage, which in a
    // fresh browser profile says onboarded=false, so the wizard is showing.
    expect(useAppStore.getState().hydrated).toBe(true)
    expect(useAppStore.getState().onboarded).toBe(false)

    // The background retry fires and the server's answer wins.
    await vi.advanceTimersByTimeAsync(HYDRATION_RETRY_DELAYS_MS[0])
    expect(useAppStore.getState().onboarded).toBe(true)
  })

  it('keeps retrying with growing delays until the server answers', async () => {
    vi.mocked(api.get)
      .mockRejectedValueOnce(new Error('timeout'))   // initial attempt
      .mockRejectedValueOnce(new Error('timeout'))   // retry 1
      .mockRejectedValueOnce(new Error('timeout'))   // retry 2
      .mockResolvedValueOnce({ onboarded: true })    // retry 3
      .mockResolvedValue({ authenticated: false })

    await useAppStore.getState().hydrateFromServer()
    expect(useAppStore.getState().onboarded).toBe(false)

    await vi.advanceTimersByTimeAsync(HYDRATION_RETRY_DELAYS_MS[0]) // retry 1 fails
    expect(useAppStore.getState().onboarded).toBe(false)
    await vi.advanceTimersByTimeAsync(HYDRATION_RETRY_DELAYS_MS[1]) // retry 2 fails
    expect(useAppStore.getState().onboarded).toBe(false)
    await vi.advanceTimersByTimeAsync(HYDRATION_RETRY_DELAYS_MS[2]) // retry 3 succeeds
    expect(useAppStore.getState().onboarded).toBe(true)
    expect(settingsCalls()).toBe(4)
  })

  it('stops retrying once the server has answered', async () => {
    vi.mocked(api.get)
      .mockRejectedValueOnce(new Error('timeout'))
      .mockResolvedValueOnce({ onboarded: true })
      .mockResolvedValue({ authenticated: false })

    await useAppStore.getState().hydrateFromServer()
    await vi.advanceTimersByTimeAsync(HYDRATION_RETRY_DELAYS_MS[0])
    const callsAfterAnswer = settingsCalls()

    await vi.advanceTimersByTimeAsync(120000)
    expect(settingsCalls()).toBe(callsAfterAnswer)
  })

  it('a genuinely new user still sees the wizard when the late answer says onboarded=false', async () => {
    vi.mocked(api.get)
      .mockRejectedValueOnce(new Error('timeout'))
      .mockResolvedValueOnce({ onboarded: false })
      .mockResolvedValue({ authenticated: false })

    await useAppStore.getState().hydrateFromServer()
    await vi.advanceTimersByTimeAsync(HYDRATION_RETRY_DELAYS_MS[0])
    expect(useAppStore.getState().onboarded).toBe(false)
  })

  it('a late retry answer never yanks a locally onboarded user back into the wizard', async () => {
    vi.mocked(api.get)
      .mockRejectedValueOnce(new Error('timeout'))
      .mockResolvedValueOnce({ onboarded: false })
      .mockResolvedValue({ authenticated: false })

    await useAppStore.getState().hydrateFromServer()
    // The user finishes the wizard while the backend is unreachable.
    useAppStore.getState().setOnboarded(true)
    // The setter itself patches the server; clear that call so the
    // assertion below only watches what the background retry does.
    vi.mocked(api.patch).mockClear()

    await vi.advanceTimersByTimeAsync(HYDRATION_RETRY_DELAYS_MS[0])
    expect(useAppStore.getState().onboarded).toBe(true)
    // And we do not push the local value over the server's explicit answer:
    // the next full page load applies the server's decision.
    expect(api.patch).not.toHaveBeenCalledWith(
      '/settings',
      expect.objectContaining({ onboarded: true }),
    )
  })

  it('does not schedule retries when the first fetch succeeds', async () => {
    vi.mocked(api.get).mockResolvedValue({})
    await useAppStore.getState().hydrateFromServer()
    const calls = settingsCalls()
    await vi.advanceTimersByTimeAsync(120000)
    expect(settingsCalls()).toBe(calls)
  })
})

describe('widget list invariants', () => {
  it('DEFAULT_DASHBOARD_WIDGETS and DASHBOARD_WIDGET_LABELS have exactly the same keys', () => {
    const labelKeys = Object.keys(DASHBOARD_WIDGET_LABELS).sort()
    const defaultKeys = [...DEFAULT_DASHBOARD_WIDGETS].sort()
    expect(defaultKeys).toEqual(labelKeys)
  })

  it('FIRST_RUN_DASHBOARD_WIDGETS is a calmer subset of the full default (G4)', () => {
    expect(FIRST_RUN_DASHBOARD_WIDGETS.length).toBeLessThan(DEFAULT_DASHBOARD_WIDGETS.length)
    expect(FIRST_RUN_DASHBOARD_WIDGETS.length).toBeGreaterThan(0)
    for (const id of FIRST_RUN_DASHBOARD_WIDGETS) {
      expect(DEFAULT_DASHBOARD_WIDGETS).toContain(id)
    }
  })

  it('gates competitive_intel and dependency_map_widget behind ENTERPRISE_DASHBOARD_WIDGETS', () => {
    expect(ENTERPRISE_DASHBOARD_WIDGETS.has('competitive_intel')).toBe(true)
    expect(ENTERPRISE_DASHBOARD_WIDGETS.has('dependency_map_widget')).toBe(true)
    expect(FIRST_RUN_DASHBOARD_WIDGETS).not.toContain('competitive_intel')
    expect(FIRST_RUN_DASHBOARD_WIDGETS).not.toContain('dependency_map_widget')
  })

  it('registers mission_control as opt-in and keeps FIRST_RUN_DASHBOARD_WIDGETS calm', () => {
    expect(DEFAULT_DASHBOARD_WIDGETS).toContain('mission_control')
    expect(DASHBOARD_WIDGET_LABELS['mission_control']).toBe('Dashboard')
    expect(DASHBOARD_WIDGET_LABELS['recent_specs']).toBe('Recent Plans')
    expect(FIRST_RUN_DASHBOARD_WIDGETS).toEqual(['briefing', 'todays_focus', 'recent_specs'])
    expect(FIRST_RUN_DASHBOARD_WIDGETS).not.toContain('mission_control')
    expect(FIRST_RUN_DASHBOARD_WIDGETS).not.toContain('quick_launch')
    expect(FIRST_RUN_DASHBOARD_WIDGETS).not.toContain('focus_first')
  })

  it('does not auto-inject mission_control into existing saved widget lists', async () => {
    localStorage.setItem('myos-dashboard-widgets', JSON.stringify(['briefing', 'todays_focus']))
    expect(readInitialDashboardWidgets()).toEqual(['briefing', 'todays_focus'])

    vi.mocked(api.get).mockResolvedValueOnce({
      dashboard_widgets: ['briefing', 'todays_focus'],
    })
    await useAppStore.getState().hydrateFromServer()
    expect(useAppStore.getState().dashboardWidgets).toEqual(['briefing', 'todays_focus'])
  })

  it('ships the six saved-view presets in the registry, off for first-run users', () => {
    const presetIds = [
      'jira_due_soon',
      'jira_new_on_plate',
      'jira_stale_mine',
      'jira_activity_on_mine',
      'conf_edited_by_me',
      'conf_stale_docs_i_own',
    ]
    for (const id of presetIds) {
      expect(DEFAULT_DASHBOARD_WIDGETS).toContain(id)
      expect(DASHBOARD_WIDGET_LABELS[id]).toBeTruthy()
      expect(FIRST_RUN_DASHBOARD_WIDGETS).not.toContain(id)
    }
  })

  it('a brand-new user (no saved widgets) starts with the calm first-run set (G4)', () => {
    localStorage.removeItem('myos-dashboard-widgets')
    expect(readInitialDashboardWidgets()).toEqual(FIRST_RUN_DASHBOARD_WIDGETS)
  })

  it('a returning user with saved widgets keeps their own set', () => {
    localStorage.setItem('myos-dashboard-widgets', JSON.stringify(['briefing', 'jira']))
    expect(readInitialDashboardWidgets()).toEqual(['briefing', 'jira'])
  })

  it('ostk_files in saved server state is stripped during hydration', async () => {
    vi.mocked(api.get).mockResolvedValueOnce({
      dashboard_widgets: ['briefing', 'ostk_files', 'todays_focus'],
    })
    await useAppStore.getState().hydrateFromServer()
    const widgets = useAppStore.getState().dashboardWidgets
    expect(widgets).not.toContain('ostk_files')
    expect(widgets).toContain('briefing')
    expect(widgets).toContain('todays_focus')
  })

  // →2924: the blockers widget flooded the task list with duplicate
  // [Blocker] tasks on every Dashboard mount, so it was removed outright.
  // Saved layouts that still carry the id must be sanitized, not crash.
  it('blockers_widget is gone from the widget registry (→2924)', () => {
    expect(DEFAULT_DASHBOARD_WIDGETS).not.toContain('blockers_widget')
    expect(DASHBOARD_WIDGET_LABELS['blockers_widget']).toBeUndefined()
  })

  it('blockers_widget in saved localStorage is stripped on read (→2924)', () => {
    localStorage.setItem('myos-dashboard-widgets', JSON.stringify(['briefing', 'blockers_widget', 'jira']))
    expect(readInitialDashboardWidgets()).toEqual(['briefing', 'jira'])
  })

  it('blockers_widget in saved server state is stripped during hydration (→2924)', async () => {
    vi.mocked(api.get).mockResolvedValueOnce({
      dashboard_widgets: ['briefing', 'blockers_widget', 'todays_focus'],
    })
    await useAppStore.getState().hydrateFromServer()
    const widgets = useAppStore.getState().dashboardWidgets
    expect(widgets).not.toContain('blockers_widget')
    expect(widgets).toContain('briefing')
    expect(widgets).toContain('todays_focus')
  })
})

// →2921: per-widget width (half or full) persisted next to the widget list.
describe('dashboard widget widths (→2921)', () => {
  beforeEach(() => {
    vi.mocked(api.get).mockReset().mockResolvedValue({})
    vi.mocked(api.patch).mockReset().mockResolvedValue({})
    cancelHydrationRetry()
    useAppStore.setState({ dashboardWidgetSizes: {} })
    try { localStorage.clear() } catch { /* noop */ }
  })

  it('next_meeting defaults to full width, everything else to half', () => {
    expect(widgetDefaultSize('next_meeting')).toBe('full')
    expect(widgetDefaultSize('todays_focus')).toBe('half')
    expect(widgetDefaultSize('quick_launch')).toBe('half')
    expect(widgetDefaultSize('some_future_widget')).toBe('half')
  })

  it('a fresh install starts with no saved widths', () => {
    localStorage.removeItem('myos-dashboard-widget-sizes')
    expect(readInitialDashboardWidgetSizes()).toEqual({})
  })

  it('saved widths in localStorage are honored and junk values dropped', () => {
    localStorage.setItem(
      'myos-dashboard-widget-sizes',
      JSON.stringify({ todays_focus: 'full', junk: 'huge' }),
    )
    expect(readInitialDashboardWidgetSizes()).toEqual({ todays_focus: 'full' })
  })

  it('setDashboardWidgetSizes updates state, localStorage, and the server', () => {
    useAppStore.getState().setDashboardWidgetSizes({ todays_focus: 'full' })
    expect(useAppStore.getState().dashboardWidgetSizes).toEqual({ todays_focus: 'full' })
    expect(JSON.parse(localStorage.getItem('myos-dashboard-widget-sizes')!)).toEqual({
      todays_focus: 'full',
    })
    expect(api.patch).toHaveBeenCalledWith('/settings', {
      dashboard_widget_sizes: { todays_focus: 'full' },
    })
  })

  it('hydrateFromServer applies server widths and drops invalid values', async () => {
    vi.mocked(api.get).mockResolvedValueOnce({
      onboarded: true,
      dashboard_widget_sizes: { todays_focus: 'full', bogus: 'huge' },
    })
    await useAppStore.getState().hydrateFromServer()
    expect(useAppStore.getState().dashboardWidgetSizes).toEqual({ todays_focus: 'full' })
  })

  it('backfills local widths to a silent server', async () => {
    useAppStore.setState({ dashboardWidgetSizes: { quick_launch: 'full' } })
    vi.mocked(api.get).mockResolvedValueOnce({ onboarded: true })
    await useAppStore.getState().hydrateFromServer()
    expect(api.patch).toHaveBeenCalledWith(
      '/settings',
      expect.objectContaining({ dashboard_widget_sizes: { quick_launch: 'full' } }),
    )
  })
})

describe('feature toggle defaults cover the whole sidebar (→2885)', () => {
  it('every nav item that can be hidden has a default entry, switched on', () => {
    const labels = DEFAULT_FEATURE_TOGGLES.map((f) => f.label)
    const navFeatureLabels = [
      'Chat', 'Tasks', 'Specs', 'Agents', 'ChatHistory',
      'Executive Summary', 'Portfolio',
      'Projects', 'Slack', 'Jira', 'Confluence',
      'Cost Tracking', 'The Arcade', 'Activity',
    ]
    for (const label of navFeatureLabels) {
      expect(labels, `missing default feature entry for ${label}`).toContain(label)
    }
    expect(labels).not.toContain('Recall')
    expect(DEFAULT_FEATURE_TOGGLES.every((f) => f.enabled)).toBe(true)
  })

  it('has no duplicate labels', () => {
    const labels = DEFAULT_FEATURE_TOGGLES.map((f) => f.label)
    expect(new Set(labels).size).toBe(labels.length)
  })

  it('migrates persisted Recall feature order slot onto ChatHistory and drops Recall', () => {
    localStorage.setItem('myos-feature-order', JSON.stringify(['Tasks', 'Recall', 'Specs']))
    const ordered = applyFeatureOrder(DEFAULT_FEATURE_TOGGLES.map((f) => ({ ...f })))
    expect(ordered.slice(0, 3).map((f) => f.label)).toEqual(['Tasks', 'ChatHistory', 'Specs'])
    expect(ordered.some((f) => f.label === 'Recall')).toBe(false)
    expect(JSON.parse(localStorage.getItem('myos-feature-order') ?? '[]')).toEqual(['Tasks', 'ChatHistory', 'Specs'])
  })

  it('deduplicates Recall and ChatHistory in persisted feature order', () => {
    localStorage.setItem('myos-feature-order', JSON.stringify(['ChatHistory', 'Tasks', 'Recall', 'Specs']))
    const ordered = applyFeatureOrder(DEFAULT_FEATURE_TOGGLES.map((f) => ({ ...f })))
    expect(ordered.slice(0, 3).map((f) => f.label)).toEqual(['ChatHistory', 'Tasks', 'Specs'])
    expect(ordered.filter((f) => f.label === 'ChatHistory')).toHaveLength(1)
  })

  it('migrates server Recall feature enabled state onto ChatHistory and drops Recall', async () => {
    localStorage.clear()
    vi.clearAllMocks()
    resetSettingsWriteBarrier()
    useAppStore.setState({ features: DEFAULT_FEATURE_TOGGLES.map((f) => ({ ...f })) })
    vi.mocked(api.get).mockResolvedValueOnce({
      onboarded: true,
      features: { Chat: true, Recall: false, Tasks: true },
    })
    await useAppStore.getState().hydrateFromServer()
    const features = useAppStore.getState().features
    expect(features.find((f) => f.label === 'ChatHistory')?.enabled).toBe(false)
    expect(features.find((f) => f.label === 'Chat')?.enabled).toBe(true)
    expect(features.some((f) => f.label === 'Recall')).toBe(false)
  })

  it('defaults mobile nav pins to Chat, Plans, Agents, Tasks, and More while respecting custom saved pins', () => {
    localStorage.removeItem('myos-mobile-nav-pins')
    expect(readInitialMobileNavPins()).toEqual(['chat', 'specs', 'agents', 'tasks', 'more'])

    localStorage.setItem('myos-mobile-nav-pins', JSON.stringify(['chat', 'projects', 'settings']))
    expect(readInitialMobileNavPins()).toEqual(['chat', 'projects', 'settings'])
  })

  it('migrates persisted recall mobile nav pin to chat and deduplicates cleanly', () => {
    localStorage.setItem('myos-mobile-nav-pins', JSON.stringify(['recall', 'agents', 'tasks', 'settings', 'more']))
    expect(readInitialMobileNavPins()).toEqual(['chat', 'agents', 'tasks', 'settings', 'more'])
    expect(JSON.parse(localStorage.getItem('myos-mobile-nav-pins') ?? '[]')).toEqual([
      'chat', 'agents', 'tasks', 'settings', 'more',
    ])

    localStorage.setItem('myos-mobile-nav-pins', JSON.stringify(['chat', 'agents', 'recall', 'tasks', 'more']))
    expect(readInitialMobileNavPins()).toEqual(['chat', 'agents', 'tasks', 'more'])
  })

  it('keeps chatStepsWideOverride transient without overwriting persisted myos-chat-width', () => {
    localStorage.setItem('myos-chat-width', '420')
    useAppStore.setState({ chatWidth: 420, chatStepsWideOverride: null })

    expect(useAppStore.getState().chatStepsWideOverride).toBeNull()
    useAppStore.getState().setChatStepsWideOverride(680)
    expect(useAppStore.getState().chatStepsWideOverride).toBe(680)
    expect(useAppStore.getState().chatWidth).toBe(420)
    expect(localStorage.getItem('myos-chat-width')).toBe('420')

    useAppStore.getState().setChatStepsWideOverride(null)
    expect(useAppStore.getState().chatStepsWideOverride).toBeNull()
    expect(localStorage.getItem('myos-chat-width')).toBe('420')
  })
})

describe('enterpriseEnabled store flag and write serialization (Work mode)', () => {
  beforeEach(() => {
    localStorage.clear()
    vi.clearAllMocks()
    mockAddPersistentToast.mockReset()
    resetSettingsWriteBarrier()
    useAppStore.setState({
      enterpriseEnabled: false,
      enterpriseSaving: false,
      enterpriseRuntimeReady: false,
      enterpriseUser: null,
    } as never)
  })

  it('defaults enterpriseEnabled, enterpriseSaving, and enterpriseRuntimeReady to false', () => {
    const state = useAppStore.getState()
    expect(state.enterpriseEnabled).toBe(false)
    expect(state.enterpriseSaving).toBe(false)
    expect(state.enterpriseRuntimeReady).toBe(false)
  })

  it('retires powerUserMode from store state and clears stale localStorage key on hydration', async () => {
    localStorage.setItem('myos-power-user-mode', 'true')
    const state = useAppStore.getState() as unknown as Record<string, unknown>
    expect('powerUserMode' in state).toBe(false)
    expect('setPowerUserMode' in state).toBe(false)

    vi.mocked(api.get).mockResolvedValueOnce({ onboarded: true, power_user_mode: true })
    await useAppStore.getState().hydrateFromServer()

    expect(localStorage.getItem('myos-power-user-mode')).toBeNull()
    const afterHydrate = useAppStore.getState() as unknown as Record<string, unknown>
    expect('powerUserMode' in afterHydrate).toBe(false)
  })

  it('setEnterpriseEnabled updates state, localStorage, and patches /settings, marking runtime ready only after PATCH resolves', async () => {
    let resolvePatch!: (v: unknown) => void
    vi.mocked(api.patch).mockImplementationOnce(
      () => new Promise((res) => { resolvePatch = res })
    )

    const pending = useAppStore.getState().setEnterpriseEnabled(true)

    expect(useAppStore.getState().enterpriseEnabled).toBe(true)
    expect(useAppStore.getState().enterpriseSaving).toBe(true)
    expect(useAppStore.getState().enterpriseRuntimeReady).toBe(false)
    expect(localStorage.getItem('myos-enterprise-enabled')).toBe('true')
    expect(api.patch).toHaveBeenCalledWith('/settings', { enterprise_enabled: true })

    // Overlapping toggle while PATCH is in flight is ignored
    void useAppStore.getState().setEnterpriseEnabled(false)
    expect(vi.mocked(api.patch)).toHaveBeenCalledTimes(1)

    resolvePatch({})
    await pending

    expect(useAppStore.getState().enterpriseEnabled).toBe(true)
    expect(useAppStore.getState().enterpriseSaving).toBe(false)
    expect(useAppStore.getState().enterpriseRuntimeReady).toBe(true)
  })

  it('setEnterpriseEnabled(false) immediately clears enterpriseRuntimeReady and enterpriseUser', async () => {
    vi.mocked(api.patch).mockResolvedValueOnce({})
    useAppStore.setState({
      enterpriseEnabled: true,
      enterpriseSaving: false,
      enterpriseRuntimeReady: true,
      enterpriseUser: { authenticated: true, email: 'alex@acme.com', role: 'admin' },
    })

    const pending = useAppStore.getState().setEnterpriseEnabled(false)
    expect(useAppStore.getState().enterpriseEnabled).toBe(false)
    expect(useAppStore.getState().enterpriseRuntimeReady).toBe(false)
    expect(useAppStore.getState().enterpriseUser).toBeNull()
    expect(localStorage.getItem('myos-enterprise-enabled')).toBe('false')

    await pending
    expect(useAppStore.getState().enterpriseSaving).toBe(false)
  })

  it('rolls back enterpriseEnabled, localStorage, and shows persistent toast if PATCH rejects', async () => {
    vi.mocked(api.patch).mockRejectedValueOnce(new Error('disk full'))

    await useAppStore.getState().setEnterpriseEnabled(true)

    expect(useAppStore.getState().enterpriseEnabled).toBe(false)
    expect(useAppStore.getState().enterpriseSaving).toBe(false)
    expect(useAppStore.getState().enterpriseRuntimeReady).toBe(false)
    expect(localStorage.getItem('myos-enterprise-enabled')).toBe('false')
    expect(mockAddPersistentToast).toHaveBeenCalledWith(
      expect.objectContaining({ title: "Couldn't save" })
    )
  })

  it('hydrateFromServer loads enterprise_enabled from /settings and syncs enterpriseRuntimeReady', async () => {
    vi.mocked(api.get).mockResolvedValueOnce({
      onboarded: true,
      enterprise_enabled: true,
    })
    await useAppStore.getState().hydrateFromServer()
    expect(useAppStore.getState().enterpriseEnabled).toBe(true)
    expect(useAppStore.getState().enterpriseRuntimeReady).toBe(true)
  })

  it('hydrateFromServer does not overwrite enterprise_enabled when a write is on the wire', async () => {
    recordSettingsWriteStart(['enterprise_enabled'])
    try {
      useAppStore.setState({ enterpriseEnabled: true, enterpriseRuntimeReady: true })
      vi.mocked(api.get).mockResolvedValueOnce({
        onboarded: true,
        enterprise_enabled: false,
      })
      await useAppStore.getState().hydrateFromServer()
      expect(useAppStore.getState().enterpriseEnabled).toBe(true)
      expect(useAppStore.getState().enterpriseRuntimeReady).toBe(true)
    } finally {
      recordSettingsWriteSettled(['enterprise_enabled'])
      cancelHydrationRetry()
    }
  })
})

describe('activeRepoPath store slice (Phase 2A)', () => {
  beforeEach(() => {
    localStorage.clear()
    vi.clearAllMocks()
    useAppStore.setState({ activeRepoPath: null } as never)
  })

  it('defaults activeRepoPath to null', () => {
    expect(useAppStore.getState().activeRepoPath).toBeNull()
  })

  it('setActiveRepoPath updates activeRepoPath and clears back to null', () => {
    useAppStore.getState().setActiveRepoPath('/Users/dev/claude/ext-repo')
    expect(useAppStore.getState().activeRepoPath).toBe('/Users/dev/claude/ext-repo')

    useAppStore.getState().setActiveRepoPath(null)
    expect(useAppStore.getState().activeRepoPath).toBeNull()
  })

  it('hydrates activeRepoPath from settings.active_repo_path via hydrateFromServer and loadSettings', async () => {
    vi.mocked(api.get).mockResolvedValueOnce({
      onboarded: true,
      active_repo_path: '/Users/dev/claude/service-a',
    })
    await useAppStore.getState().loadSettings()
    expect(useAppStore.getState().activeRepoPath).toBe('/Users/dev/claude/service-a')

    vi.mocked(api.get).mockResolvedValueOnce({
      onboarded: true,
      active_repo_path: null,
    })
    await useAppStore.getState().hydrateFromServer()
    expect(useAppStore.getState().activeRepoPath).toBeNull()
  })
})

describe('coreNavOrder store slice (default landing screen & drag order)', () => {
  beforeEach(() => {
    localStorage.clear()
    vi.clearAllMocks()
    useAppStore.setState({ coreNavOrder: [...DEFAULT_CORE_NAV_ORDER] })
  })

  it('defaults to the 5 core routes in default order', () => {
    expect([...DEFAULT_CORE_NAV_ORDER]).toEqual(['/', '/chat', '/specs', '/tasks', '/agents'])
    expect(useAppStore.getState().coreNavOrder).toEqual(['/', '/chat', '/specs', '/tasks', '/agents'])
  })

  it('setCoreNavOrder sanitizes duplicates, unknown routes, and appends missing routes in default order', () => {
    useAppStore.getState().setCoreNavOrder(['/tasks', '/bogus', '/tasks', '/chat'])
    expect(useAppStore.getState().coreNavOrder).toEqual(['/tasks', '/chat', '/', '/specs', '/agents'])
    expect(JSON.parse(localStorage.getItem('myos-core-nav-order')!)).toEqual([
      '/tasks',
      '/chat',
      '/',
      '/specs',
      '/agents',
    ])
  })

  it('sanitizeCoreNavOrder handles non-array and empty inputs safely', () => {
    expect(sanitizeCoreNavOrder(null)).toEqual(['/', '/chat', '/specs', '/tasks', '/agents'])
    expect(sanitizeCoreNavOrder([])).toEqual(['/', '/chat', '/specs', '/tasks', '/agents'])
  })

  it('readInitialCoreNavOrder hydrates from localStorage and recovers from malformed JSON', () => {
    localStorage.setItem('myos-core-nav-order', JSON.stringify(['/agents', '/chat']))
    expect(readInitialCoreNavOrder()).toEqual(['/agents', '/chat', '/', '/specs', '/tasks'])

    localStorage.setItem('myos-core-nav-order', '{not-json')
    expect(readInitialCoreNavOrder()).toEqual(['/', '/chat', '/specs', '/tasks', '/agents'])
  })

  it('reorderCoreNav moves a route to the target slot and persists to localStorage', () => {
    useAppStore.getState().reorderCoreNav('/chat', '/')
    expect(useAppStore.getState().coreNavOrder).toEqual(['/chat', '/', '/specs', '/tasks', '/agents'])
    expect(JSON.parse(localStorage.getItem('myos-core-nav-order')!)).toEqual([
      '/chat',
      '/',
      '/specs',
      '/tasks',
      '/agents',
    ])

    useAppStore.getState().reorderCoreNav('/chat', '/tasks')
    expect(useAppStore.getState().coreNavOrder).toEqual(['/', '/specs', '/tasks', '/chat', '/agents'])
  })

  it('reorderCoreNav ignores same-route or invalid route arguments', () => {
    useAppStore.getState().reorderCoreNav('/chat', '/chat')
    useAppStore.getState().reorderCoreNav('/unknown', '/')
    useAppStore.getState().reorderCoreNav('/', '/unknown')
    expect(useAppStore.getState().coreNavOrder).toEqual(['/', '/chat', '/specs', '/tasks', '/agents'])
    expect(localStorage.getItem('myos-core-nav-order')).toBeNull()
  })

  it('getDefaultLandingRoute returns the first valid route or falls back to /', () => {
    expect(getDefaultLandingRoute(['/chat', '/', '/specs', '/tasks', '/agents'])).toBe('/chat')
    expect(getDefaultLandingRoute([])).toBe('/')
    expect(getDefaultLandingRoute(['/invalid'])).toBe('/')
  })
})
