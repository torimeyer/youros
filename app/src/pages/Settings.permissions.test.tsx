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
const mockedApiPatch = vi.mocked(api.patch)

function renderSettings(darkMode = false) {
  useAppStore.setState({
    osName: 'yourOS',
    darkMode,
    accentColor: 'blue',
    enterpriseEnabled: false,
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
  const result = render(
    <MemoryRouter>
      <Settings />
    </MemoryRouter>,
  )
  const prefsTab = screen.getAllByRole('button').find((b) => b.textContent?.trim() === 'Preferences')
  if (prefsTab) fireEvent.click(prefsTab)
  return result
}

describe('Settings: Agent & Chat Permissions', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockedApiGet.mockResolvedValue({})
    mockedApiPatch.mockResolvedValue({})
  })

  it('renders the Agent & Chat Permissions card with Autonomous (default) selected when backend returns autonomous', async () => {
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/settings') return Promise.resolve({ agent_permission_mode: 'autonomous' })
      return Promise.resolve({})
    })

    renderSettings(false)

    const card = screen.getByTestId('agent-permissions-card')
    expect(card).toBeInTheDocument()
    expect(within(card).getByRole('heading', { name: 'Agent & Chat Permissions' })).toBeInTheDocument()

    const autonomousRadio = within(card).getByRole('radio', { name: /Autonomous \(default\)/i }) as HTMLInputElement
    const askRadio = within(card).getByRole('radio', {
      name: /Ask before running commands or editing files/i,
    }) as HTMLInputElement

    await waitFor(() => {
      expect(autonomousRadio.checked).toBe(true)
      expect(askRadio.checked).toBe(false)
    })

    expect(
      within(card).getByText(
        'Agents and Claude chat run commands and edit files automatically without pausing on every step. Best for parallel background work.',
      ),
    ).toBeInTheDocument()
    expect(
      within(card).getByText(
        'Switches Claude sessions out of auto-approve mode so commands and file edits ask for confirmation first. Applies to new sessions and turns.',
      ),
    ).toBeInTheDocument()
    expect(
      within(card).getByText(
        'Built-in yourOS shell and email tools always ask for a one-time confirmation in chat.',
      ),
    ).toBeInTheDocument()
  })

  it('defaults to Autonomous (default) when backend omits agent_permission_mode', async () => {
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/settings') return Promise.resolve({})
      return Promise.resolve({})
    })

    renderSettings(true)

    const card = screen.getByTestId('agent-permissions-card')
    const autonomousRadio = within(card).getByRole('radio', { name: /Autonomous \(default\)/i }) as HTMLInputElement
    const askRadio = within(card).getByRole('radio', {
      name: /Ask before running commands or editing files/i,
    }) as HTMLInputElement

    await waitFor(() => {
      expect(autonomousRadio.checked).toBe(true)
      expect(askRadio.checked).toBe(false)
    })
  })

  it('renders with ask_before_edits selected when backend returns ask_before_edits initially', async () => {
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/settings') return Promise.resolve({ agent_permission_mode: 'ask_before_edits' })
      return Promise.resolve({})
    })

    renderSettings(false)

    const card = screen.getByTestId('agent-permissions-card')
    const autonomousRadio = within(card).getByRole('radio', { name: /Autonomous \(default\)/i }) as HTMLInputElement
    const askRadio = within(card).getByRole('radio', {
      name: /Ask before running commands or editing files/i,
    }) as HTMLInputElement

    await waitFor(() => {
      expect(askRadio.checked).toBe(true)
      expect(autonomousRadio.checked).toBe(false)
    })
  })

  it('sends ask_before_edits and updates selection when Ask before running commands or editing files is clicked', async () => {
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/settings') return Promise.resolve({ agent_permission_mode: 'autonomous' })
      return Promise.resolve({})
    })
    mockedApiPatch.mockResolvedValue({})

    renderSettings(false)

    const card = screen.getByTestId('agent-permissions-card')
    const askRadio = within(card).getByRole('radio', {
      name: /Ask before running commands or editing files/i,
    }) as HTMLInputElement
    const autonomousRadio = within(card).getByRole('radio', { name: /Autonomous \(default\)/i }) as HTMLInputElement

    fireEvent.click(askRadio)

    expect(askRadio.checked).toBe(true)
    expect(autonomousRadio.checked).toBe(false)
    expect(mockedApiPatch).toHaveBeenCalledWith('/settings', {
      agent_permission_mode: 'ask_before_edits',
    })

    await waitFor(() => {
      const status = within(card).getByTestId('agent-permissions-status')
      expect(status).toHaveTextContent(/saved/i)
      expect(status).toHaveAttribute('role', 'status')
    })
  })

  it('sends autonomous when switching back to Autonomous (default)', async () => {
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/settings') return Promise.resolve({ agent_permission_mode: 'ask_before_edits' })
      return Promise.resolve({})
    })
    mockedApiPatch.mockResolvedValue({})

    renderSettings(true)

    const card = screen.getByTestId('agent-permissions-card')
    const autonomousRadio = within(card).getByRole('radio', { name: /Autonomous \(default\)/i }) as HTMLInputElement
    const askRadio = within(card).getByRole('radio', {
      name: /Ask before running commands or editing files/i,
    }) as HTMLInputElement

    await waitFor(() => {
      expect(askRadio.checked).toBe(true)
    })

    fireEvent.click(autonomousRadio)

    expect(autonomousRadio.checked).toBe(true)
    expect(askRadio.checked).toBe(false)
    expect(mockedApiPatch).toHaveBeenCalledWith('/settings', {
      agent_permission_mode: 'autonomous',
    })

    await waitFor(() => {
      const status = within(card).getByTestId('agent-permissions-status')
      expect(status).toHaveTextContent(/saved/i)
    })
  })

  it('shows error feedback and reverts selection when saving fails', async () => {
    mockedApiGet.mockImplementation((path: string) => {
      if (path === '/settings') return Promise.resolve({ agent_permission_mode: 'autonomous' })
      return Promise.resolve({})
    })
    mockedApiPatch.mockRejectedValueOnce(new Error('network error'))

    renderSettings(false)

    const card = screen.getByTestId('agent-permissions-card')
    const askRadio = within(card).getByRole('radio', {
      name: /Ask before running commands or editing files/i,
    }) as HTMLInputElement
    const autonomousRadio = within(card).getByRole('radio', { name: /Autonomous \(default\)/i }) as HTMLInputElement

    fireEvent.click(askRadio)

    await waitFor(() => {
      const status = within(card).getByTestId('agent-permissions-status')
      expect(status).toHaveAttribute('role', 'alert')
      expect(status).toHaveTextContent(/could not save/i)
    })

    expect(autonomousRadio.checked).toBe(true)
    expect(askRadio.checked).toBe(false)
    expect(mockAddPersistentToast).toHaveBeenCalledWith(
      expect.objectContaining({ title: "Couldn't save" }),
    )
  })
})
