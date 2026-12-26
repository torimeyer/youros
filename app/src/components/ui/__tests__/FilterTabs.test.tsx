import React from 'react'
import { render, screen, fireEvent } from '@testing-library/react'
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

  it('renders responsive shortLabel spans when shortLabel is provided', () => {
    const usageTabs: FilterTabItem[] = [
      { id: 'overview', label: 'Overview', shortLabel: 'Overview', testId: 'tab-overview' },
      { id: 'plans', label: 'Plans and Quotas', shortLabel: 'Plans', testId: 'tab-plans' },
      { id: 'history', label: 'History and Projects', shortLabel: 'History', testId: 'tab-history' },
    ]

    render(
      <FilterTabs
        items={usageTabs}
        activeId="overview"
        onChange={vi.fn()}
        semantics="tabs"
      />
    )

    const plansBtn = screen.getByTestId('tab-plans')
    const mobileSpan = plansBtn.querySelector('span.sm\\:hidden')
    const desktopSpan = plansBtn.querySelector('span.hidden.sm\\:inline')
    expect(mobileSpan).not.toBeNull()
    expect(mobileSpan).toHaveTextContent('Plans')
    expect(desktopSpan).not.toBeNull()
    expect(desktopSpan).toHaveTextContent('Plans and Quotas')
  })

  it('supports semantics="tabs" with role="tablist", role="tab", aria-selected, min-h-[44px], and arrow key navigation', () => {
    const onChange = vi.fn()
    const usageTabs: FilterTabItem[] = [
      { id: 'overview', label: 'Overview', testId: 'tab-overview' },
      { id: 'plans', label: 'Plans and Quotas', shortLabel: 'Plans', testId: 'tab-plans' },
      { id: 'history', label: 'History and Projects', shortLabel: 'History', testId: 'tab-history' },
    ]

    render(
      <FilterTabs
        items={usageTabs}
        activeId="overview"
        onChange={onChange}
        semantics="tabs"
      />
    )

    const tablist = screen.getByRole('tablist', { name: 'Sections' })
    expect(tablist).toBeInTheDocument()

    const tabs = screen.getAllByRole('tab')
    expect(tabs).toHaveLength(3)
    expect(tabs[0]).toHaveAttribute('aria-selected', 'true')
    expect(tabs[0]).toHaveAttribute('tabIndex', '0')
    expect(tabs[0]).not.toHaveAttribute('aria-pressed')
    expect(tabs[0].className).toContain('min-h-[44px]')

    expect(tabs[1]).toHaveAttribute('aria-selected', 'false')
    expect(tabs[1]).toHaveAttribute('tabIndex', '-1')

    fireEvent.keyDown(tabs[0], { key: 'ArrowRight' })
    expect(onChange).toHaveBeenCalledWith('plans')
    expect(document.activeElement).toBe(tabs[1])

    onChange.mockClear()
    fireEvent.keyDown(tabs[0], { key: 'ArrowLeft' })
    expect(onChange).toHaveBeenCalledWith('history')
    expect(document.activeElement).toBe(tabs[2])
  })
})
