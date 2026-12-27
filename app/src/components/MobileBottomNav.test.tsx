import { describe, it, expect, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, act } from '@testing-library/react'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { MobileBottomNav } from './MobileBottomNav'
import { useAppStore } from '../stores/app'
import { useRunningAgentsStore } from '../stores/runningAgents'

function LocationDisplay() {
  const location = useLocation()
  return <div data-testid="current-path">{location.pathname}</div>
}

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

  it('renders Chat, Agents, Tasks, Settings, and More tabs in default order', () => {
    useAppStore.setState({ mobileNavPins: ['chat', 'agents', 'tasks', 'settings', 'more'] })
    render(
      <MemoryRouter initialEntries={['/more']}>
        <MobileBottomNav />
      </MemoryRouter>,
    )

    const buttons = screen.getAllByRole('button')
    expect(buttons.map((b) => b.getAttribute('data-testid'))).toEqual([
      'mobile-nav-chat',
      'mobile-nav-agents',
      'mobile-nav-tasks',
      'mobile-nav-settings',
      'mobile-nav-more',
    ])
    expect(screen.getByTestId('mobile-nav-more')).toHaveAttribute('aria-current', 'page')
    expect(screen.queryByTestId('mobile-nav-agents-badge')).not.toBeInTheDocument()
  })

  it('marks Settings active when on the settings page', () => {
    useAppStore.setState({ mobileNavPins: ['chat', 'agents', 'tasks', 'settings', 'more'] })
    render(
      <MemoryRouter initialEntries={['/settings']}>
        <MobileBottomNav />
      </MemoryRouter>,
    )

    expect(screen.getByTestId('mobile-nav-settings')).toHaveAttribute('aria-current', 'page')
    expect(screen.getByTestId('mobile-nav-more')).not.toHaveAttribute('aria-current')
    expect(screen.getByTestId('mobile-nav-agents')).not.toHaveAttribute('aria-current')
    expect(screen.getByTestId('mobile-nav-tasks')).not.toHaveAttribute('aria-current')
  })

  it('shows live running agent badge when agents are active', () => {
    useAppStore.setState({ mobileNavPins: ['chat', 'agents', 'tasks', 'settings', 'more'] })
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
    useAppStore.setState({ mobileNavPins: ['chat', 'agents', 'tasks', 'settings', 'more'] })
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

  it('closes chat and navigates when Agents, Tasks, or More tab is tapped', () => {
    useAppStore.setState({ chatOpen: true, mobileNavPins: ['chat', 'agents', 'tasks', 'settings', 'more'] })
    render(
      <MemoryRouter initialEntries={['/']}>
        <LocationDisplay />
        <MobileBottomNav />
      </MemoryRouter>,
    )

    fireEvent.click(screen.getByTestId('mobile-nav-tasks'))
    expect(useAppStore.getState().chatOpen).toBe(false)
    expect(screen.getByTestId('current-path')).toHaveTextContent('/tasks')

    act(() => {
      useAppStore.setState({ chatOpen: true })
    })
    fireEvent.click(screen.getByTestId('mobile-nav-agents'))
    expect(useAppStore.getState().chatOpen).toBe(false)
    expect(screen.getByTestId('current-path')).toHaveTextContent('/agents')

    act(() => {
      useAppStore.setState({ chatOpen: true })
    })
    fireEvent.click(screen.getByTestId('mobile-nav-more'))
    expect(useAppStore.getState().chatOpen).toBe(false)
    expect(screen.getByTestId('current-path')).toHaveTextContent('/more')
  })

  it('hides the bottom nav while the mobile virtual keyboard is open', () => {
    useAppStore.setState({ mobileNavPins: ['chat', 'agents', 'tasks', 'settings', 'more'] })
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
