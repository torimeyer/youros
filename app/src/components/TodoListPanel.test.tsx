import { fireEvent, render, screen } from '@testing-library/react'
import { describe, it, expect } from 'vitest'
import { TodoListPanel } from './TodoListPanel'
import type { Todo } from './TodoListPanel'

describe('TodoListPanel', () => {
  it('renders nothing when todos is empty', () => {
    const { container } = render(<TodoListPanel todos={[]} />)
    expect(container.firstChild).toBeNull()
  })

  it('renders panel with testid, Steps label, and no task.md badge when todos exist', () => {
    const todos: Todo[] = [{ subject: 'Do something', status: 'pending' }]
    render(<TodoListPanel todos={todos} />)
    const panel = screen.getByTestId('todo-list-panel')
    expect(panel).toBeTruthy()
    expect(panel).toHaveAttribute('aria-label', 'Steps')
    expect(screen.getByText('Steps')).toBeTruthy()
    expect(screen.queryByText('task.md')).toBeNull()
  })

  it('renders pending status with ▸ icon', () => {
    const todos: Todo[] = [{ subject: 'Pending task', status: 'pending' }]
    render(<TodoListPanel todos={todos} />)
    const item = screen.getByTestId('todo-item-pending')
    expect(item).toBeTruthy()
    expect(item.textContent).toContain('▸')
    expect(item.textContent).toContain('Pending task')
  })

  it('renders in_progress status with ◔ icon and activeForm label', () => {
    const todos: Todo[] = [
      { subject: 'Running task', status: 'in_progress', activeForm: 'Running the task' },
    ]
    render(<TodoListPanel todos={todos} />)
    const item = screen.getByTestId('todo-item-in_progress')
    expect(item).toBeTruthy()
    expect(item.textContent).toContain('◔')
    expect(item.textContent).toContain('Running the task')
  })

  it('renders in_progress with subject when no activeForm', () => {
    const todos: Todo[] = [{ subject: 'Active task', status: 'in_progress' }]
    render(<TodoListPanel todos={todos} />)
    const item = screen.getByTestId('todo-item-in_progress')
    expect(item.textContent).toContain('Active task')
  })

  it('renders completed status with ✓ icon', () => {
    const todos: Todo[] = [{ subject: 'Done task', status: 'completed' }]
    render(<TodoListPanel todos={todos} />)
    const item = screen.getByTestId('todo-item-completed')
    expect(item).toBeTruthy()
    expect(item.textContent).toContain('✓')
    expect(item.textContent).toContain('Done task')
  })

  it('renders multiple todos with correct testids', () => {
    const todos: Todo[] = [
      { subject: 'Task 1', status: 'completed' },
      { subject: 'Task 2', status: 'in_progress' },
      { subject: 'Task 3', status: 'pending' },
    ]
    render(<TodoListPanel todos={todos} />)
    expect(screen.getByTestId('todo-item-completed')).toBeTruthy()
    expect(screen.getByTestId('todo-item-in_progress')).toBeTruthy()
    expect(screen.getByTestId('todo-item-pending')).toBeTruthy()
  })
})

it('summarizes remaining work and groups the numbered steps', () => {
  render(<TodoListPanel todos={[
    {subject: 'Read', status: 'completed', minutes: 3, group: 'Review'},
    {subject: 'Verify', status: 'in_progress', minutes: 2},
    {subject: 'Publish', status: 'pending', minutes: 1},
  ]} />)
  expect(screen.getByText(/1 of 3 steps done.*33%.*2 left.*~3m remaining/)).toBeTruthy()
  expect(screen.getByText('Review')).toBeTruthy()
  expect(screen.getByRole('progressbar')).toHaveAttribute('value', '1')
  expect(screen.getByText('2. Verify')).toBeTruthy()
})

it('starts as one line on a phone so the conversation stays visible', () => {
  const original = window.matchMedia
  window.matchMedia = ((query: string) => ({ matches: query.includes('max-width') })) as unknown as typeof window.matchMedia
  try {
    render(<TodoListPanel title="TestFlight" todos={[
      { subject: 'Bump version', status: 'completed' },
      { subject: 'Archive for App Store', status: 'in_progress' },
    ]} />)
    expect(screen.getByTestId('current-step')).toHaveTextContent('Now: Archive for App Store')
    expect(screen.queryByTestId('todo-item-completed')).toBeNull()
    fireEvent.click(screen.getByRole('button'))
    expect(screen.getByTestId('todo-item-completed')).toBeInTheDocument()
    expect(screen.queryByTestId('current-step')).toBeNull()
  } finally {
    window.matchMedia = original
  }
})
