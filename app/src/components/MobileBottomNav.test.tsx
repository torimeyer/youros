import { describe, it, expect, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, act } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { MobileBottomNav } from './MobileBottomNav'
import { useAppStore } from '../stores/app'
import { useRunningAgentsStore } from '../stores/runningAgents'

describe('MobileBottomNav', () => {
  const originalInnerWidth = window.innerWidth
  const originalInnerHeight = window.innerHeight
  const originalVisualViewport = window.visualViewport

  beforeEach(() => {
    useAppStore.setState({ chatOpen: false })
    useRunningAgentsStore.setState({ count: 0, agents: [], connected: false, lastUpdatedAt: null })
  })

  afterEach(() => {
    Object.defineProperty(window, 'innerWidth', {
      writable: true,
      configurable: true,
      value: originalInnerWidth,
    })
    Object.defineProperty(window, 'innerHeight', {
      writable: true,
      configurable: true,
      value: originalInnerHeight,
    })
    Object.defineProperty(window, 'visualViewport', {
      writable: true,
      configurable: true,
      value: originalVisualViewport,
    })
  })

  it('renders Chat, Agents, Tasks, and Home tabs in phone-first order', () => {
    render(
      <MemoryRouter initialEntries={['/']}>
        <MobileBottomNav />
      </MemoryRouter>,
    )

    const buttons = screen.getAllByRole('button')
    expect(buttons.map((b) => b.getAttribute('data-testid'))).toEqual([
      'mobile-nav-chat',
      'mobile-nav-agents',
      'mobile-nav-tasks',
      'mobile-nav-home',
    ])
    expect(screen.getByTestId('mobile-nav-home')).toHaveAttribute('aria-current', 'page')
    expect(screen.queryByTestId('mobile-nav-agents-badge')).not.toBeInTheDocument()
  })

  it('shows live running agent badge when agents are active', () => {
    useRunningAgentsStore.setState({
      count: 3,
      agents: [
        { name: 'alpha', status: 'running' },
        { name: 'beta', status: 'running' },
        { name: 'gamma', status: 'running' },
      ],
      connected: true,
      lastUpdatedAt: new Date().toISOString(),
    })

    render(
      <MemoryRouter initialEntries={['/']}>
        <MobileBottomNav />
      </MemoryRouter>,
    )

    expect(screen.getByTestId('mobile-nav-agents-badge')).toHaveTextContent('3')
  })

  it('activates chat on Chat tap and never toggles it off when already active', () => {
    render(
      <MemoryRouter initialEntries={['/']}>
        <MobileBottomNav />
      </MemoryRouter>,
    )

    fireEvent.click(screen.getByTestId('mobile-nav-chat'))
    expect(useAppStore.getState().chatOpen).toBe(true)

    fireEvent.click(screen.getByTestId('mobile-nav-chat'))
    expect(useAppStore.getState().chatOpen).toBe(true)
  })

  it('closes chat when Agents, Tasks, or Home tab is tapped', () => {
    useAppStore.setState({ chatOpen: true })
    render(
      <MemoryRouter initialEntries={['/']}>
        <MobileBottomNav />
      </MemoryRouter>,
    )

    fireEvent.click(screen.getByTestId('mobile-nav-tasks'))
    expect(useAppStore.getState().chatOpen).toBe(false)

    act(() => {
      useAppStore.setState({ chatOpen: true })
    })
    fireEvent.click(screen.getByTestId('mobile-nav-agents'))
    expect(useAppStore.getState().chatOpen).toBe(false)

    act(() => {
      useAppStore.setState({ chatOpen: true })
    })
    fireEvent.click(screen.getByTestId('mobile-nav-home'))
    expect(useAppStore.getState().chatOpen).toBe(false)
  })

  it('hides the bottom nav while the mobile virtual keyboard is open', () => {
    Object.defineProperty(window, 'innerWidth', { writable: true, configurable: true, value: 390 })
    Object.defineProperty(window, 'innerHeight', { writable: true, configurable: true, value: 844 })
    Object.defineProperty(window, 'visualViewport', {
      writable: true,
      configurable: true,
      value: {
        height: 520,
        addEventListener: () => {},
        removeEventListener: () => {},
      },
    })

    render(
      <MemoryRouter initialEntries={['/']}>
        <MobileBottomNav />
      </MemoryRouter>,
    )

    expect(screen.queryByTestId('mobile-bottom-nav')).not.toBeInTheDocument()
  })
})
