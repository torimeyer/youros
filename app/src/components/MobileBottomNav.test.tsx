import { describe, it, expect, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, act } from '@testing-library/react'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { ALL_MOBILE_NAV_ITEMS, MobileBottomNav } from './MobileBottomNav'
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

  it.each([
    [1, ['chat'], 'grid-cols-1'],
    [2, ['chat', 'tasks'], 'grid-cols-2'],
    [3, ['chat', 'agents', 'tasks'], 'grid-cols-3'],
    [4, ['chat', 'agents', 'tasks', 'settings'], 'grid-cols-4'],
    [5, ['chat', 'agents', 'tasks', 'settings', 'more'], 'grid-cols-5'],
  ])('renders %i pinned tab(s) using static Tailwind class %s', (count, pins, expectedGridClass) => {
    useAppStore.setState({ mobileNavPins: pins })
    render(
      <MemoryRouter initialEntries={['/']}>
        <MobileBottomNav />
      </MemoryRouter>,
    )

    const buttons = screen.getAllByRole('button')
    expect(buttons).toHaveLength(count)
    const grid = screen.getByTestId('mobile-bottom-nav-grid')
    expect(grid.className).toContain(expectedGridClass)
  })

  it('deduplicates duplicate pins and filters out invalid pin IDs', () => {
    useAppStore.setState({
      mobileNavPins: ['chat', 'invalid-id', 'chat', 'tasks', 'tasks', 'also-invalid'],
    })
    render(
      <MemoryRouter initialEntries={['/']}>
        <MobileBottomNav />
      </MemoryRouter>,
    )

    const buttons = screen.getAllByRole('button')
    expect(buttons.map((b) => b.getAttribute('data-testid'))).toEqual([
      'mobile-nav-chat',
      'mobile-nav-tasks',
    ])
    expect(screen.getByTestId('mobile-bottom-nav-grid').className).toContain('grid-cols-2')
  })

  it('clamps more than 5 valid pins to 5 items with grid-cols-5', () => {
    useAppStore.setState({
      mobileNavPins: ['chat', 'agents', 'tasks', 'settings', 'more', 'specs', 'activity'],
    })
    render(
      <MemoryRouter initialEntries={['/']}>
        <MobileBottomNav />
      </MemoryRouter>,
    )

    const buttons = screen.getAllByRole('button')
    expect(buttons).toHaveLength(5)
    expect(screen.getByTestId('mobile-bottom-nav-grid').className).toContain('grid-cols-5')
  })

  it('falls back to default pins when pin array is empty or all invalid', () => {
    useAppStore.setState({ mobileNavPins: [] })
    const { rerender } = render(
      <MemoryRouter initialEntries={['/']}>
        <MobileBottomNav />
      </MemoryRouter>,
    )

    expect(screen.getAllByRole('button')).toHaveLength(5)
    expect(screen.getByTestId('mobile-bottom-nav-grid').className).toContain('grid-cols-5')

    act(() => {
      useAppStore.setState({ mobileNavPins: ['does-not-exist', 'nope'] })
    })
    rerender(
      <MemoryRouter initialEntries={['/']}>
        <MobileBottomNav />
      </MemoryRouter>,
    )

    expect(screen.getAllByRole('button')).toHaveLength(5)
    expect(screen.getByTestId('mobile-bottom-nav-grid').className).toContain('grid-cols-5')
  })

  it('applies horizontal safe-area padding for landscape iPhone viewports', () => {
    useAppStore.setState({ mobileNavPins: ['chat', 'agents', 'tasks', 'settings', 'more'] })
    render(
      <MemoryRouter initialEntries={['/']}>
        <MobileBottomNav />
      </MemoryRouter>,
    )

    const nav = screen.getByTestId('mobile-bottom-nav')
    expect(nav.className).toContain('pl-[env(safe-area-inset-left,0px)]')
    expect(nav.className).toContain('pr-[env(safe-area-inset-right,0px)]')
  })

  it('uses high-contrast dark-mode border and inactive tab text classes', () => {
    useAppStore.setState({ chatOpen: true, mobileNavPins: ['chat', 'agents', 'tasks', 'settings', 'more'] })
    render(
      <MemoryRouter initialEntries={['/']}>
        <MobileBottomNav />
      </MemoryRouter>,
    )

    const nav = screen.getByTestId('mobile-bottom-nav')
    expect(nav.className).toContain('dark:border-slate-700')

    const activeChat = screen.getByTestId('mobile-nav-chat')
    expect(activeChat.className).toContain('dark:text-blue-400')

    const inactiveAgents = screen.getByTestId('mobile-nav-agents')
    expect(inactiveAgents.className).toContain('dark:text-slate-300')
  })

  it('has a single Chat item with no separate Recall item and deduplicates legacy recall pins', () => {
    expect(ALL_MOBILE_NAV_ITEMS.filter((item) => item.label === 'Chat')).toHaveLength(1)
    expect(ALL_MOBILE_NAV_ITEMS.some((item) => item.id === 'recall')).toBe(false)

    useAppStore.setState({ mobileNavPins: ['chat', 'recall', 'agents', 'tasks', 'more'] })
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
      'mobile-nav-more',
    ])
  })

  it('marks Chat active on /chat even when chatOpen is false', () => {
    useAppStore.setState({ chatOpen: false, mobileNavPins: ['chat', 'agents', 'tasks', 'settings', 'more'] })
    render(
      <MemoryRouter initialEntries={['/chat']}>
        <MobileBottomNav />
      </MemoryRouter>,
    )

    const chatBtn = screen.getByTestId('mobile-nav-chat')
    expect(chatBtn).toHaveAttribute('aria-pressed', 'true')
    expect(chatBtn.className).toContain('text-blue-600')
  })

  it('labels the root / item as Dashboard', () => {
    const homeItem = ALL_MOBILE_NAV_ITEMS.find((item) => item.id === 'home')
    expect(homeItem?.label).toBe('Dashboard')
    expect(homeItem?.path).toBe('/')
  })
})
