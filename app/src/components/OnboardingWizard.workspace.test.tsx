import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import OnboardingWizard from './OnboardingWizard'
import { useAppStore } from '../stores/app'
import { api, ApiError } from '../lib/api'

vi.mock('../lib/api', () => {
  class MockApiError extends Error {
    response: { status: number; data: { detail?: string } }
    constructor(status: number, detail?: string) {
      super(detail || `HTTP ${status}`)
      this.response = { status, data: { detail } }
    }
  }
  return {
    api: {
      get: vi.fn().mockResolvedValue({}),
      post: vi.fn().mockResolvedValue({}),
      put: vi.fn().mockResolvedValue({}),
      patch: vi.fn().mockResolvedValue({}),
      delete: vi.fn().mockResolvedValue({}),
    },
    ApiError: MockApiError,
  }
})

const localStorageMock = (() => {
  let store: Record<string, string> = {}
  return {
    getItem: vi.fn((key: string) => store[key] ?? null),
    setItem: vi.fn((key: string, value: string) => { store[key] = value }),
    removeItem: vi.fn((key: string) => { delete store[key] }),
    clear: vi.fn(() => { store = {} }),
  }
})()
Object.defineProperty(window, 'localStorage', { value: localStorageMock })

const SAMPLE_PROVIDERS = {
  providers: [
    {
      id: 'claude',
      name: 'Claude',
      status: 'ready',
      detected_path: '/opt/homebrew/bin/claude',
      plain_status: 'Connected',
      action_label: 'Manage',
    },
    {
      id: 'gemini',
      name: 'Gemini',
      status: 'needs_sign_in',
      detected_path: '/opt/homebrew/bin/agy',
      plain_status: 'Installed, sign in to connect',
      action_label: 'Sign in',
    },
    {
      id: 'codex',
      name: 'Codex',
      status: 'install_required',
      detected_path: null,
      plain_status: 'Install required',
      action_label: 'Install Codex',
    },
  ],
  ready_count: 1,
  minimum_required: 1,
}

describe('OnboardingWizard first-run workspace & 3-provider onboarding', () => {
  beforeEach(() => {
    window.history.replaceState({}, '', '/')
    localStorageMock.clear()
    useAppStore.setState({
      onboarded: false,
      enterpriseEnabled: false,
      osName: 'yourOS',
      darkMode: false,
      defaultChatModel: 'claude',
      instanceMode: 'personal',
      orgName: '',
      teamAccentColor: '#6366f1',
      displayOsName: () => 'yourOS',
      setInstanceMode: vi.fn() as unknown as (mode: 'personal' | 'team') => void,
      setOrgName: vi.fn(),
      setAgentsLastViewed: vi.fn() as unknown as (v: string) => void,
    })
    vi.mocked(api.get).mockReset()
    vi.mocked(api.post).mockReset()
    vi.mocked(api.patch).mockReset()
    vi.mocked(api.post).mockResolvedValue({})
    vi.mocked(api.patch).mockResolvedValue({})
  })

  it('shows workspace folder picker when needs_folder_choice is true and saves the chosen path', async () => {
    vi.mocked(api.get).mockImplementation(((path: string) => {
      if (path === '/onboarding/workspace') {
        return Promise.resolve({
          configured: false,
          needs_folder_choice: true,
          workspace_root: null,
          suggested_default: '/Users/alex/Projects',
        })
      }
      if (path === '/onboarding/providers') {
        return Promise.resolve(SAMPLE_PROVIDERS)
      }
      return Promise.resolve({})
    }) as typeof api.get)

    vi.mocked(api.post).mockImplementation(((path: string, body: unknown) => {
      if (path === '/onboarding/workspace') {
        return Promise.resolve({
          configured: true,
          needs_folder_choice: false,
          workspace_root: (body as { path: string }).path,
          created: true,
          source: 'settings',
        })
      }
      return Promise.resolve({})
    }) as typeof api.post)

    render(<OnboardingWizard />)

    const card = await screen.findByTestId('workspace-folder-card')
    expect(card).toBeInTheDocument()

    const input = screen.getByTestId('workspace-folder-input') as HTMLInputElement
    expect(input.value).toBe('/Users/alex/Projects')

    fireEvent.change(input, { target: { value: '/Users/alex/Work/my-app' } })
    fireEvent.click(screen.getByTestId('workspace-save-button'))

    await waitFor(() => {
      expect(vi.mocked(api.post)).toHaveBeenCalledWith('/onboarding/workspace', {
        path: '/Users/alex/Work/my-app',
        create_if_missing: true,
      })
    })

    const savedBanner = await screen.findByTestId('workspace-saved-banner')
    expect(savedBanner).toHaveTextContent('/Users/alex/Work/my-app')
  })

  it('shows inline validation error when POST /onboarding/workspace returns 400', async () => {
    vi.mocked(api.get).mockImplementation(((path: string) => {
      if (path === '/onboarding/workspace') {
        return Promise.resolve({
          configured: false,
          needs_folder_choice: true,
          workspace_root: null,
          suggested_default: '/Users/alex/Projects',
        })
      }
      return Promise.resolve({})
    }) as typeof api.get)

    const MockErr = ApiError as unknown as new (status: number, detail?: string) => Error
    vi.mocked(api.post).mockImplementation(((path: string) => {
      if (path === '/onboarding/workspace') {
        return Promise.reject(
          new MockErr(400, 'Cannot use a folder inside an application bundle. Choose a folder in your home directory.')
        )
      }
      return Promise.resolve({})
    }) as typeof api.post)

    render(<OnboardingWizard />)

    const input = await screen.findByTestId('workspace-folder-input')
    fireEvent.change(input, { target: { value: '/Applications/yourOS.app/Contents/Resources' } })
    fireEvent.click(screen.getByTestId('workspace-save-button'))

    const err = await screen.findByTestId('workspace-folder-error')
    expect(err).toHaveTextContent(/application bundle/i)
  })

  it('hides workspace picker when workspace is already configured', async () => {
    vi.mocked(api.get).mockImplementation(((path: string) => {
      if (path === '/onboarding/workspace') {
        return Promise.resolve({
          configured: true,
          needs_folder_choice: false,
          workspace_root: '/Users/alex/Projects',
          suggested_default: '/Users/alex/Projects',
        })
      }
      return Promise.resolve({})
    }) as typeof api.get)

    render(<OnboardingWizard />)
    await waitFor(() => expect(vi.mocked(api.get)).toHaveBeenCalledWith('/onboarding/workspace'))
    expect(screen.queryByTestId('workspace-folder-card')).not.toBeInTheDocument()
  })

  it('displays Claude, Gemini, and Codex plain-English provider summary cards with minimum reassurance', async () => {
    vi.mocked(api.get).mockImplementation(((path: string) => {
      if (path === '/onboarding/providers') {
        return Promise.resolve(SAMPLE_PROVIDERS)
      }
      return Promise.resolve({})
    }) as typeof api.get)

    render(<OnboardingWizard />)

    const summary = await screen.findByTestId('onboarding-providers-summary')
    expect(summary).toHaveTextContent('You only need one connected AI tool to get started.')

    const claudeCard = screen.getByTestId('provider-summary-claude')
    expect(claudeCard).toHaveTextContent('Claude')
    expect(claudeCard).toHaveTextContent('Connected')

    const geminiCard = screen.getByTestId('provider-summary-gemini')
    expect(geminiCard).toHaveTextContent('Gemini')
    expect(geminiCard).toHaveTextContent('Installed, sign in to connect')

    const codexCard = screen.getByTestId('provider-summary-codex')
    expect(codexCard).toHaveTextContent('Codex')
    expect(codexCard).toHaveTextContent('Install required')
  })
})
