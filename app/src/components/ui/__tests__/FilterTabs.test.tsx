import React from 'react'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, it, expect, vi } from 'vitest'
import FilterTabs, { type FilterTabItem } from '../FilterTabs'

const sampleItems: FilterTabItem[] = [
  { id: 'all', label: 'All', count: 12, icon: 'inbox', testId: 'tab-all' },
  { id: 'open', label: 'Open', count: 5, testId: 'tab-open' },
  { id: 'done', label: 'Done', testId: 'tab-done' },
]

describe('FilterTabs', () => {
  it('renders underline variant by default with counts, icons, testIds, and aria-pressed', () => {
    render(
      <FilterTabs
        items={sampleItems}
        activeId="all"
        onChange={vi.fn()}
        ariaLabel="Task status filter"
        testId="task-filter-tabs"
      />
    )

    const root = screen.getByTestId('task-filter-tabs')
    expect(root).toBeInTheDocument()
    expect(root.className).toContain('border-b')

    const allTab = screen.getByTestId('tab-all')
    const openTab = screen.getByTestId('tab-open')
    const doneTab = screen.getByTestId('tab-done')

    expect(allTab).toHaveAttribute('type', 'button')
    expect(allTab).toHaveAttribute('aria-pressed', 'true')
    expect(openTab).toHaveAttribute('aria-pressed', 'false')
    expect(doneTab).toHaveAttribute('aria-pressed', 'false')

    expect(allTab).toHaveTextContent('All')
    expect(allTab).toHaveTextContent('12')
    expect(openTab).toHaveTextContent('5')
    expect(allTab.querySelector('.material-symbols-outlined')).toBeTruthy()
  })

  it('calls onChange with clicked item id', async () => {
    const user = userEvent.setup()
    const onChange = vi.fn()

    render(
      <FilterTabs
        items={sampleItems}
        activeId="all"
        onChange={onChange}
      />
    )

    await user.click(screen.getByTestId('tab-open'))
    expect(onChange).toHaveBeenCalledTimes(1)
    expect(onChange).toHaveBeenCalledWith('open')
  })

  it('renders pills variant and supports trailing slot and blue accent', () => {
    render(
      <FilterTabs
        items={sampleItems}
        activeId="open"
        onChange={vi.fn()}
        variant="pills"
        accent="blue"
        trailing={<span data-testid="trailing-slot">Sort: Newest</span>}
        testId="pills-tabs"
      />
    )

    const openTab = screen.getByTestId('tab-open')
    expect(openTab).toHaveAttribute('aria-pressed', 'true')
    expect(openTab.className).toContain('bg-blue-600')
    expect(openTab.className).toContain('text-white')

    expect(screen.getByTestId('trailing-slot')).toHaveTextContent('Sort: Newest')
  })

  it('never applies bare text-white on light inactive tabs in either variant', () => {
    const { rerender } = render(
      <FilterTabs
        items={sampleItems}
        activeId="all"
        onChange={vi.fn()}
        variant="underline"
      />
    )

    const inactiveUnderline = screen.getByTestId('tab-open')
    const underlineTokens = inactiveUnderline.className.split(/\s+/)
    expect(underlineTokens).not.toContain('text-white')
    expect(underlineTokens).toContain('text-slate-600')

    rerender(
      <FilterTabs
        items={sampleItems}
        activeId="all"
        onChange={vi.fn()}
        variant="pills"
      />
    )

    const inactivePill = screen.getByTestId('tab-open')
    const pillTokens = inactivePill.className.split(/\s+/)
    expect(pillTokens).not.toContain('text-white')
    expect(pillTokens).toContain('text-slate-600')
  })
})
