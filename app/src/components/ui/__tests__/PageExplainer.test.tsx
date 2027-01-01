import React from 'react'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { describe, it, expect, beforeEach } from 'vitest'
import PageExplainer from '../PageExplainer'

describe('PageExplainer', () => {
  beforeEach(() => {
    window.localStorage.clear()
  })

  it('renders description and chatHint', () => {
    render(
      <PageExplainer
        description="Track every task across your workspace."
        chatHint="Add them here or tell an AI to in chat."
      />
    )

    expect(screen.getByText('Track every task across your workspace.')).toBeInTheDocument()
    expect(screen.getByText('Add them here or tell an AI to in chat.')).toBeInTheDocument()
  })

  it('renders optional title, secondaryText, and learnMore link', () => {
    render(
      <MemoryRouter>
        <PageExplainer
          title="What are Specs?"
          description="Specs turn rough ideas into concrete acceptance criteria."
          secondaryText="The flow: Draft a spec, promote it, then track tasks."
          learnMoreLabel="Read the guide"
          learnMoreTo="/docs/specs"
          testId="specs-explainer"
        />
      </MemoryRouter>
    )

    const explainer = screen.getByTestId('specs-explainer')
    expect(explainer).toBeInTheDocument()
    expect(explainer.className).not.toContain('bg-slate-100')

    const heading = screen.getByText('What are Specs?')
    expect(heading).toBeInTheDocument()
    expect(heading.className).toContain('text-slate-900')

    expect(
      screen.getByText('The flow: Draft a spec, promote it, then track tasks.')
    ).toBeInTheDocument()

    const link = screen.getByRole('link', { name: 'Read the guide' })
    expect(link).toHaveAttribute('href', '/docs/specs')
  })

  it('supports card variant styling with light and dark contrast', () => {
    render(
      <PageExplainer
        description="Card explainer copy."
        variant="card"
        testId="card-explainer"
      />
    )

    const explainer = screen.getByTestId('card-explainer')
    expect(explainer.className).toContain('bg-slate-100')
    expect(explainer.className).toContain('dark:bg-slate-900/60')
    expect(explainer.className).toContain('shadow-sm')
  })

  it('hides on dismiss click and persists dismissal in localStorage', async () => {
    const user = userEvent.setup()
    const key = 'explainer:tasks:dismissed'

    const { unmount } = render(
      <PageExplainer
        description="Dismissible explainer text."
        dismissKey={key}
        testId="dismissible-explainer"
      />
    )

    expect(screen.getByTestId('dismissible-explainer')).toBeInTheDocument()
    const dismissButton = screen.getByRole('button', { name: /dismiss/i })
    await user.click(dismissButton)

    expect(screen.queryByTestId('dismissible-explainer')).toBeNull()
    expect(window.localStorage.getItem(key)).toBeTruthy()

    unmount()

    render(
      <PageExplainer
        description="Dismissible explainer text."
        dismissKey={key}
        testId="dismissible-explainer"
      />
    )
    expect(screen.queryByTestId('dismissible-explainer')).toBeNull()
  })

  it('does not render a dismiss button when dismissKey is omitted', () => {
    render(<PageExplainer description="Always visible." />)
    expect(screen.queryByRole('button', { name: /dismiss/i })).toBeNull()
  })
})
