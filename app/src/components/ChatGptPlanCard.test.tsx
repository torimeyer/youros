import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const capMock = vi.hoisted(() => ({
  isNativePlatform: false,
  browserOpen: vi.fn().mockResolvedValue(undefined),
}))

vi.mock('@capacitor/core', () => ({
  Capacitor: {
    isNativePlatform: () => capMock.isNativePlatform,
  },
  registerPlugin: () => ({}),
}))

vi.mock('@capacitor/browser', () => ({
  Browser: {
    open: (opts: { url: string }) => capMock.browserOpen(opts),
  },
}))

import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { ChatGptPlanCard } from './ChatGptPlanCard'
import { api } from '../lib/api'

vi.mock('../lib/api', () => ({ api: { get: vi.fn(), post: vi.fn() } }))

const show = (status: object) => {
  vi.mocked(api.get).mockResolvedValue(status)
  render(<ChatGptPlanCard className="" />)
}

describe('ChatGptPlanCard', () => {
  beforeEach(() => vi.clearAllMocks())
  afterEach(() => vi.restoreAllMocks())

  it('shows who is connected, with usage and disconnect', async () => {
    show({ state: 'ready', email: 'a@b.c' })
    expect(await screen.findByText(/Connected as a@b.c/)).toBeInTheDocument()
    expect(screen.getByText('Manage usage')).toHaveAttribute('href', 'https://chatgpt.com/settings/usage')
    vi.mocked(api.post).mockResolvedValue({ confirmed: false })
    fireEvent.click(screen.getByText('Disconnect'))
    expect(await screen.findByRole('alert')).toHaveTextContent("didn't confirm")
  })

  it('opens the ChatGPT page during the click', async () => {
    const tab = { opener: window, location: { href: '' }, close: vi.fn() }
    const open = vi.spyOn(window, 'open').mockReturnValue(tab as unknown as Window)
    show({ state: 'needs_sign_in' })
    vi.mocked(api.post).mockResolvedValue({ url: 'https://auth.openai.com/x' })
    fireEvent.click(await screen.findByText('Continue with ChatGPT'))
    expect(open).toHaveBeenCalled()
    await waitFor(() => expect(tab.location.href).toBe('https://auth.openai.com/x'))
    expect(tab.opener).toBeNull()
  })

  it('explains a blocked pop-up and a failed start', async () => {
    vi.spyOn(window, 'open').mockReturnValue(null)
    show({ state: 'needs_sign_in' })
    vi.mocked(api.post).mockResolvedValueOnce({ url: 'https://x' })
    fireEvent.click(await screen.findByText('Continue with ChatGPT'))
    expect(await screen.findByRole('alert')).toHaveTextContent('Allow pop-ups')
    vi.mocked(api.post).mockRejectedValueOnce(new Error('x'))
    fireEvent.click(screen.getByText('Continue with ChatGPT'))
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent("couldn't start"))
  })

  it.each([
    ['plan_off', "isn't allowed to use your plan yet"],
    ['not_installed', 'Codex is not installed'],
    ['too_old', 'too old for yourOS'],
  ])('explains %s', async (state, words) => {
    show({ state })
    expect(await screen.findByTestId('chatgpt-plan-card')).toHaveTextContent(words)
  })

  it('shows why the last sign-in failed', async () => {
    show({ state: 'needs_sign_in', problem: 'You chose not to connect ChatGPT.' })
    expect(await screen.findByRole('alert')).toHaveTextContent('chose not to connect')
  })

  it('opens ChatGPT sign-in via native Browser on native iOS without calling window.open', async () => {
    capMock.isNativePlatform = true
    capMock.browserOpen.mockClear()
    const openSpy = vi.spyOn(window, 'open')
    try {
      show({ state: 'needs_sign_in' })
      vi.mocked(api.post).mockResolvedValue({ url: 'https://auth.openai.com/ios' })
      fireEvent.click(await screen.findByText('Continue with ChatGPT'))
      await waitFor(() =>
        expect(capMock.browserOpen).toHaveBeenCalledWith({ url: 'https://auth.openai.com/ios' }),
      )
      expect(openSpy).not.toHaveBeenCalled()
    } finally {
      capMock.isNativePlatform = false
    }
  })

  it('hides outbound Manage usage and Get Codex links on native iOS', async () => {
    capMock.isNativePlatform = true
    try {
      vi.mocked(api.get).mockResolvedValue({ state: 'ready', email: 'demo@example.com' })
      const readyView = render(<ChatGptPlanCard className="" />)
      expect(await screen.findByText(/Connected as demo@example.com/)).toBeInTheDocument()
      expect(screen.queryByText('Manage usage')).toBeNull()
      readyView.unmount()

      vi.mocked(api.get).mockResolvedValue({ state: 'not_installed' })
      const missingView = render(<ChatGptPlanCard className="" />)
      expect(await screen.findByText(/Codex is not installed/i)).toBeInTheDocument()
      expect(screen.queryByText('Get Codex')).toBeNull()
      missingView.unmount()
    } finally {
      capMock.isNativePlatform = false
    }
  })
})
