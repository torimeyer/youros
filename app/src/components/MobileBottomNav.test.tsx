import { describe, it, expect, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { MobileBottomNav } from './MobileBottomNav'
import { useAppStore } from '../stores/app'
import { useRunningAgentsStore } from '../stores/runningAgents'

describe('MobileBottomNav', () => {
  beforeEach(() => {
    useAppStore.setState({ chatOpen: false })
    useRunningAgentsStore.setState({ count: 0, agents: [], connected: false, lastUpdatedAt: null })
  })

  it('renders Home, Agents, Tasks, and Chat tabs', () => {
    render(
      <MemoryRouter initialEntries={['/']}>
        <MobileBottomNav />
      </MemoryRouter>,
    )

    expect(screen.getByTestId('mobile-nav-home')).toHaveAttribute('aria-current', 'page')
    expect(screen.getByTestId('mobile-nav-agents')).toBeInTheDocument()
    expect(screen.getByTestId('mobile-nav-tasks')).toBeInTheDocument()
    expect(screen.getByTestId('mobile-nav-chat')).toBeInTheDocument()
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

  it('toggles chat drawer when Chat tab is tapped', () => {
    render(
      <MemoryRouter initialEntries={['/']}>
        <MobileBottomNav />
      </MemoryRouter>,
    )

    fireEvent.click(screen.getByTestId('mobile-nav-chat'))
    expect(useAppStore.getState().chatOpen).toBe(true)
  })
})
