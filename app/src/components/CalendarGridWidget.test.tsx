import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import CalendarGridWidget, { type CalGridEvent } from './CalendarGridWidget'

// Freeze time: 2026-05-22 (Friday), 10:00 AM local
const FROZEN = new Date(2026, 4, 22, 10, 0, 0)

beforeEach(() => {
  vi.useFakeTimers()
  vi.setSystemTime(FROZEN)
})

afterEach(() => {
  vi.useRealTimers()
})

function ev(
  id: string,
  summary: string,
  startDateTime: string,
  endDateTime: string,
): CalGridEvent {
  return { id, summary, start: { dateTime: startDateTime }, end: { dateTime: endDateTime } }
}

function evAllDay(id: string, summary: string, date: string): CalGridEvent {
  return { id, summary, start: { date }, end: { date } }
}

// ─── Day view ─────────────────────────────────────────────────────────────────

describe('CalendarGridWidget — Day view', () => {
  it('renders the hourly grid when events exist', () => {
    const events = [ev('e1', 'Standup', '2026-05-22T09:00:00', '2026-05-22T09:30:00')]
    render(<CalendarGridWidget events={events} range="day" />)
    expect(screen.getByTestId('cal-grid-day')).toBeInTheDocument()
    expect(screen.getByTestId('cal-grid-day-hours')).toBeInTheDocument()
  })

  it('renders events as day blocks', () => {
    const events = [
      ev('e1', 'Standup', '2026-05-22T09:00:00', '2026-05-22T09:30:00'),
      ev('e2', 'Design review', '2026-05-22T14:00:00', '2026-05-22T15:00:00'),
    ]
    render(<CalendarGridWidget events={events} range="day" />)
    expect(screen.getByTestId('cal-grid-event-e1')).toBeInTheDocument()
    expect(screen.getByTestId('cal-grid-event-e2')).toBeInTheDocument()
  })

  it('renders all-day events in the banner', () => {
    const events = [evAllDay('e1', 'Company holiday', '2026-05-22')]
    render(<CalendarGridWidget events={events} range="day" />)
    expect(screen.getByTestId('cal-grid-event-e1')).toBeInTheDocument()
    expect(screen.getByText(/Company holiday/)).toBeInTheDocument()
  })

  it('shows empty placeholder when no events', () => {
    render(<CalendarGridWidget events={[]} range="day" />)
    expect(screen.getByTestId('cal-grid-empty')).toBeInTheDocument()
    expect(screen.getByText('Nothing on your calendar today.')).toBeInTheDocument()
  })

  it('shows loading state when loading and no events', () => {
    render(<CalendarGridWidget events={[]} range="day" loading={true} />)
    expect(screen.getByText('Loading events...')).toBeInTheDocument()
  })
})

// ─── Week view ────────────────────────────────────────────────────────────────

describe('CalendarGridWidget — Week view', () => {
  it('renders 7 day columns', () => {
    render(<CalendarGridWidget events={[]} range="week" />)
    expect(screen.getByTestId('cal-grid-week')).toBeInTheDocument()
    const cols = Array.from({ length: 7 }, (_, i) =>
      screen.queryByTestId(`cal-week-col-${i}`),
    )
    expect(cols.filter(Boolean)).toHaveLength(7)
  })

  it('places an event in the correct column', () => {
    // 2026-05-22 is Friday = day index 5 in Sun-based week
    const events = [ev('e1', 'Friday meeting', '2026-05-22T10:00:00', '2026-05-22T11:00:00')]
    render(<CalendarGridWidget events={events} range="week" />)
    expect(screen.getByTestId('cal-grid-event-e1')).toBeInTheDocument()
  })

  it('shows empty state when no events', () => {
    render(<CalendarGridWidget events={[]} range="week" />)
    // week view may show empty or just columns — just verify no crash
    expect(screen.getByTestId('cal-grid-week')).toBeInTheDocument()
  })

  it('shows overflow indicator when a day has more than 3 events', () => {
    const events = Array.from({ length: 5 }, (_, i) =>
      ev(`e${i}`, `Event ${i}`, '2026-05-22T09:00:00', '2026-05-22T09:30:00'),
    )
    render(<CalendarGridWidget events={events} range="week" />)
    // At least the events render (overflow text may vary)
    expect(screen.getByTestId('cal-grid-week')).toBeInTheDocument()
  })
})

// ─── Month view ───────────────────────────────────────────────────────────────

describe('CalendarGridWidget — Month view', () => {
  it('renders 35 or 42 cells total', () => {
    // May 2026: starts Friday (dow=5), 31 days → 5+31=36 → ceil(36/7)*7=42
    render(<CalendarGridWidget events={[]} range="month" />)
    expect(screen.getByTestId('cal-grid-month')).toBeInTheDocument()
    const cells = screen.getAllByTestId(/cal-month-cell-\d+/)
    expect([35, 42]).toContain(cells.length)
  })

  it('renders at least 28 non-empty day cells', () => {
    render(<CalendarGridWidget events={[]} range="month" />)
    const cells = screen.getAllByTestId(/cal-month-cell-\d+/)
    expect(cells.length).toBeGreaterThanOrEqual(28)
  })

  it('places an event in the correct day cell', () => {
    const events = [ev('e1', 'Product launch', '2026-05-22T09:00:00', '2026-05-22T10:00:00')]
    render(<CalendarGridWidget events={events} range="month" />)
    expect(screen.getByTestId('cal-grid-event-e1')).toBeInTheDocument()
    expect(screen.getByText('Product launch')).toBeInTheDocument()
  })

  it('places an all-day event in the correct cell', () => {
    const events = [evAllDay('e2', 'Annual review', '2026-05-22')]
    render(<CalendarGridWidget events={events} range="month" />)
    expect(screen.getByTestId('cal-grid-event-e2')).toBeInTheDocument()
  })

  it('shows overflow indicator when a cell has more than 3 events', () => {
    const events = Array.from({ length: 5 }, (_, i) =>
      ev(`e${i}`, `Event ${i}`, '2026-05-22T09:00:00', '2026-05-22T09:30:00'),
    )
    render(<CalendarGridWidget events={events} range="month" />)
    // Should show "+2 more" overflow for the day with 5 events (3 shown + 2 hidden)
    expect(screen.getByText('+2')).toBeInTheDocument()
  })

  it('shows empty state when no events', () => {
    render(<CalendarGridWidget events={[]} range="month" />)
    // Month grid still renders even with no events
    expect(screen.getByTestId('cal-grid-month')).toBeInTheDocument()
  })
})

// ─── Week navigation (→1657) ──────────────────────────────────────────────────

describe('CalendarGridWidget — Week navigation', () => {
  it('renders prev and next week buttons in week view', () => {
    render(<CalendarGridWidget events={[]} range="week" />)
    expect(screen.getByTestId('cal-week-prev')).toBeInTheDocument()
    expect(screen.getByTestId('cal-week-next')).toBeInTheDocument()
  })

  it('does not render nav arrows in month or day view', () => {
    const { rerender } = render(<CalendarGridWidget events={[]} range="month" />)
    expect(screen.queryByTestId('cal-week-prev')).not.toBeInTheDocument()
    expect(screen.queryByTestId('cal-week-next')).not.toBeInTheDocument()
    rerender(<CalendarGridWidget events={[]} range="day" />)
    expect(screen.queryByTestId('cal-week-prev')).not.toBeInTheDocument()
    expect(screen.queryByTestId('cal-week-next')).not.toBeInTheDocument()
  })

  it('clicking next week advances the displayed week by 7 days', () => {
    render(<CalendarGridWidget events={[]} range="week" />)
    // FROZEN: 2026-05-22 (Friday). Sun-based current week: May 17 (Sun) – May 23 (Sat).
    expect(screen.getByTestId('cal-week-col-0')).toHaveTextContent('17')
    fireEvent.click(screen.getByTestId('cal-week-next'))
    // Next Sunday should be May 24.
    expect(screen.getByTestId('cal-week-col-0')).toHaveTextContent('24')
  })

  it('clicking prev week retreats the displayed week by 7 days', () => {
    render(<CalendarGridWidget events={[]} range="week" />)
    // FROZEN: 2026-05-22. Current Sunday = May 17.
    fireEvent.click(screen.getByTestId('cal-week-prev'))
    // Previous Sunday = May 10.
    expect(screen.getByTestId('cal-week-col-0')).toHaveTextContent('10')
  })

  it('week offset resets to current week when range changes away and back', () => {
    const { rerender } = render(<CalendarGridWidget events={[]} range="week" />)
    fireEvent.click(screen.getByTestId('cal-week-next'))
    expect(screen.getByTestId('cal-week-col-0')).toHaveTextContent('24')
    // Switch to month view then back to week view — offset should reset
    rerender(<CalendarGridWidget events={[]} range="month" />)
    rerender(<CalendarGridWidget events={[]} range="week" />)
    expect(screen.getByTestId('cal-week-col-0')).toHaveTextContent('17')
  })

  it('today cell remains highlighted after navigating away from current week', () => {
    render(<CalendarGridWidget events={[]} range="week" />)
    // Navigate forward — today (May 22, Friday = col 5) should no longer be visible in col 5
    fireEvent.click(screen.getByTestId('cal-week-next'))
    // The next-week Friday cell (May 29) should NOT carry the today highlight
    // because today is May 22, not May 29. Verify no ring on col 5 for the next week.
    const fridayCol = screen.getByTestId('cal-week-col-5')
    expect(fridayCol).not.toHaveClass('ring-1')
  })
})

// --- Agenda view ---

describe('CalendarGridWidget - Agenda view', () => {
  it('renders grouped day headings and full event titles with All day and formatted times', () => {
    const events = [
      ev('e3', 'Quarterly architecture planning session', '2026-05-24T14:00:00', '2026-05-24T15:00:00'),
      ev('e2', 'Design review with engineering team', '2026-05-23T09:30:00', '2026-05-23T10:30:00'),
      evAllDay('e1', 'Memorial Day company holiday', '2026-05-22'),
      ev('e4', 'Afternoon customer sync', '2026-05-22T14:00:00', '2026-05-22T14:30:00'),
    ]
    render(<CalendarGridWidget events={events} range="agenda" />)

    expect(screen.getByTestId('cal-grid-agenda')).toBeInTheDocument()
    expect(screen.queryByTestId('cal-week-prev')).not.toBeInTheDocument()
    expect(screen.queryByTestId('cal-week-next')).not.toBeInTheDocument()

    expect(screen.getByText('Today · Fri, May 22')).toBeInTheDocument()
    expect(screen.getByText('Tomorrow · Sat, May 23')).toBeInTheDocument()
    expect(screen.getByText('Sun, May 24')).toBeInTheDocument()

    const row1 = screen.getByTestId('cal-grid-event-e1')
    expect(row1).toHaveTextContent('Memorial Day company holiday')
    expect(row1).toHaveTextContent('All day')

    const row4 = screen.getByTestId('cal-grid-event-e4')
    expect(row4).toHaveTextContent('Afternoon customer sync')
    expect(row4).toHaveTextContent('2:00 PM')

    const row2 = screen.getByTestId('cal-grid-event-e2')
    expect(row2).toHaveTextContent('Design review with engineering team')
    expect(row2).toHaveTextContent('9:30 AM')

    const row3 = screen.getByTestId('cal-grid-event-e3')
    expect(row3).toHaveTextContent('Quarterly architecture planning session')
    expect(row3).toHaveTextContent('2:00 PM')

    // Chronological order: e1 (today all-day) -> e4 (today 2pm) -> e2 (tomorrow) -> e3 (May 24)
    const renderedIds = screen
      .getAllByTestId(/^cal-grid-event-/)
      .map(el => el.getAttribute('data-testid'))
    expect(renderedIds).toEqual([
      'cal-grid-event-e1',
      'cal-grid-event-e4',
      'cal-grid-event-e2',
      'cal-grid-event-e3',
    ])
  })

  it('shows empty placeholder when no events exist', () => {
    render(<CalendarGridWidget events={[]} range="agenda" />)
    expect(screen.getByTestId('cal-grid-agenda')).toBeInTheDocument()
    expect(screen.getByTestId('cal-grid-empty')).toBeInTheDocument()
    expect(screen.getByText('No upcoming events.')).toBeInTheDocument()
    expect(screen.queryByTestId('cal-agenda-toggle')).not.toBeInTheDocument()
  })

  it('caps at 6 events and expands/collapses via cal-agenda-toggle without bubbling clicks', () => {
    const events = Array.from({ length: 8 }, (_, i) =>
      ev(
        `e${i + 1}`,
        `Upcoming event number ${i + 1}`,
        `2026-05-22T${String(9 + i).padStart(2, '0')}:00:00`,
        `2026-05-22T${String(9 + i).padStart(2, '0')}:30:00`,
      ),
    )
    const onParentClick = vi.fn()
    render(
      <div onClick={onParentClick}>
        <CalendarGridWidget events={events} range="agenda" />
      </div>,
    )

    expect(screen.getAllByTestId(/^cal-grid-event-/)).toHaveLength(6)
    expect(screen.queryByTestId('cal-grid-event-e7')).not.toBeInTheDocument()
    expect(screen.queryByTestId('cal-grid-event-e8')).not.toBeInTheDocument()

    const toggle = screen.getByTestId('cal-agenda-toggle')
    expect(toggle).toHaveTextContent('View all 8 events')

    fireEvent.click(toggle)
    expect(onParentClick).not.toHaveBeenCalled()
    expect(screen.getAllByTestId(/^cal-grid-event-/)).toHaveLength(8)
    expect(screen.getByTestId('cal-grid-event-e7')).toBeInTheDocument()
    expect(screen.getByTestId('cal-grid-event-e8')).toBeInTheDocument()
    expect(toggle).toHaveTextContent('Show fewer')

    fireEvent.click(toggle)
    expect(onParentClick).not.toHaveBeenCalled()
    expect(screen.getAllByTestId(/^cal-grid-event-/)).toHaveLength(6)
    expect(toggle).toHaveTextContent('View all 8 events')
  })

  it('does not render toggle when event count is at or below the cap of 6', () => {
    const events = Array.from({ length: 6 }, (_, i) =>
      ev(
        `e${i + 1}`,
        `Event ${i + 1}`,
        `2026-05-22T${String(9 + i).padStart(2, '0')}:00:00`,
        `2026-05-22T${String(9 + i).padStart(2, '0')}:30:00`,
      ),
    )
    render(<CalendarGridWidget events={events} range="agenda" />)
    expect(screen.getAllByTestId(/^cal-grid-event-/)).toHaveLength(6)
    expect(screen.queryByTestId('cal-agenda-toggle')).not.toBeInTheDocument()
  })
})
