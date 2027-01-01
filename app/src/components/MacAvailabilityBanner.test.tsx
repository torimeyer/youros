import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, fireEvent, act } from '@testing-library/react'
import { MacAvailabilityBanner, WAKEUP_RECONNECT_GRACE_MS } from './MacAvailabilityBanner'
import {
  clearMacWakeInfo,
  getMacWakeInfo,
  saveMacWakeInfo,
} from '../lib/serverOrigin'
import { sendWakeOnLan } from '../lib/nativeBridge'

describe('MacAvailabilityBanner', () => {
  beforeEach(() => {
    vi.useFakeTimers()
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('renders nothing when status is online', () => {
    const { container } = render(<MacAvailabilityBanner status="online" />)
    expect(container.firstChild).toBeNull()
  })

  it('renders Check again without Wake Mac when canWakeMac is false', () => {
    const onRetry = vi.fn()
    const { getByRole, queryByRole, queryByText } = render(
      <MacAvailabilityBanner
        status="mac_asleep"
        onRetry={onRetry}
        canWakeMac={false}
        onWakeMac={vi.fn()}
      />,
    )

    expect(getByRole('button', { name: 'Check again' })).toBeTruthy()
    expect(queryByRole('button', { name: 'Wake Mac' })).toBeNull()
    expect(queryByText('Works on home Wi-Fi')).toBeNull()
  })

  it('renders Wake Mac alongside Check again with home Wi-Fi note when canWakeMac is true', () => {
    const { getByRole, getByText } = render(
      <MacAvailabilityBanner
        status="mac_asleep"
        onRetry={vi.fn()}
        canWakeMac={true}
        onWakeMac={vi.fn()}
      />,
    )

    expect(getByRole('button', { name: 'Wake Mac' })).toBeTruthy()
    expect(getByRole('button', { name: 'Check again' })).toBeTruthy()
    expect(getByText('Works on home Wi-Fi')).toBeTruthy()
  })

  it('calls onWakeMac, shows Waking Mac..., and polls onRetry at 2.5s and 5.5s', () => {
    const onWakeMac = vi.fn().mockResolvedValue(true)
    const onRetry = vi.fn()

    const { getByRole } = render(
      <MacAvailabilityBanner
        status="mac_asleep"
        onRetry={onRetry}
        canWakeMac={true}
        onWakeMac={onWakeMac}
      />,
    )

    const wakeBtn = getByRole('button', { name: 'Wake Mac' }) as HTMLButtonElement
    fireEvent.click(wakeBtn)

    expect(onWakeMac).toHaveBeenCalledTimes(1)
    expect(getByRole('button', { name: 'Waking Mac...' })).toBeTruthy()
    expect((getByRole('button', { name: 'Waking Mac...' }) as HTMLButtonElement).disabled).toBe(true)
    expect(onRetry).not.toHaveBeenCalled()

    act(() => {
      vi.advanceTimersByTime(2500)
    })
    expect(onRetry).toHaveBeenCalledTimes(1)
    expect(getByRole('button', { name: 'Waking Mac...' })).toBeTruthy()

    act(() => {
      vi.advanceTimersByTime(3000)
    })
    expect(onRetry).toHaveBeenCalledTimes(2)
    expect(getByRole('button', { name: 'Wake Mac' })).toBeTruthy()
  })

  it('cancels pending wake retry timers if Mac comes back online early', () => {
    const onWakeMac = vi.fn().mockResolvedValue(true)
    const onRetry = vi.fn()

    const { getByRole, rerender } = render(
      <MacAvailabilityBanner
        status="mac_asleep"
        onRetry={onRetry}
        canWakeMac={true}
        onWakeMac={onWakeMac}
      />,
    )

    fireEvent.click(getByRole('button', { name: 'Wake Mac' }))

    rerender(
      <MacAvailabilityBanner
        status="online"
        onRetry={onRetry}
        canWakeMac={true}
        onWakeMac={onWakeMac}
      />,
    )

    act(() => {
      vi.advanceTimersByTime(6000)
    })
    expect(onRetry).not.toHaveBeenCalled()
  })

  it('waits 1500ms before showing transient reconnecting banner when reconnectGraceMs is set, and never flashes if online within grace window', () => {
    expect(WAKEUP_RECONNECT_GRACE_MS).toBe(1500)
    const { queryByTestId, rerender } = render(
      <MacAvailabilityBanner status="reconnecting" reconnectGraceMs={WAKEUP_RECONNECT_GRACE_MS} />,
    )

    expect(queryByTestId('mac-availability-banner')).toBeNull()

    act(() => {
      vi.advanceTimersByTime(200)
    })
    expect(queryByTestId('mac-availability-banner')).toBeNull()

    // Quick 200ms wakeup check succeeds: banner never appears.
    rerender(<MacAvailabilityBanner status="online" reconnectGraceMs={WAKEUP_RECONNECT_GRACE_MS} />)
    act(() => {
      vi.advanceTimersByTime(2000)
    })
    expect(queryByTestId('mac-availability-banner')).toBeNull()

    // Slow wakeup check exceeding 1500ms reveals reconnecting banner after grace period.
    rerender(
      <MacAvailabilityBanner status="reconnecting" reconnectGraceMs={WAKEUP_RECONNECT_GRACE_MS} />,
    )
    expect(queryByTestId('mac-availability-banner')).toBeNull()
    act(() => {
      vi.advanceTimersByTime(1499)
    })
    expect(queryByTestId('mac-availability-banner')).toBeNull()
    act(() => {
      vi.advanceTimersByTime(1)
    })
    expect(queryByTestId('mac-availability-banner')?.getAttribute('data-status')).toBe(
      'reconnecting',
    )
  })

  it('shows confirmed offline states and manual retry reconnecting state immediately without waiting for grace period', () => {
    const { queryByTestId, rerender } = render(
      <MacAvailabilityBanner status="mac_asleep" reconnectGraceMs={WAKEUP_RECONNECT_GRACE_MS} />,
    )
    expect(queryByTestId('mac-availability-banner')?.getAttribute('data-status')).toBe('mac_asleep')

    rerender(<MacAvailabilityBanner status="reconnecting" reconnectGraceMs={0} />)
    expect(queryByTestId('mac-availability-banner')?.getAttribute('data-status')).toBe(
      'reconnecting',
    )
  })
})

describe('Wake-on-LAN client storage and bridge helpers', () => {
  beforeEach(() => {
    window.localStorage.clear()
  })

  afterEach(() => {
    window.localStorage.clear()
  })

  it('saves, reads, and clears Mac wake info keyed by origin', () => {
    const origin = 'https://mymac.tail123.ts.net'
    saveMacWakeInfo(origin, {
      macAddress: 'AA:BB:CC:DD:EE:FF',
      broadcastAddress: '192.168.1.255',
    })

    expect(getMacWakeInfo(origin)).toEqual({
      macAddress: 'aa:bb:cc:dd:ee:ff',
      broadcastAddress: '192.168.1.255',
    })

    clearMacWakeInfo(origin)
    expect(getMacWakeInfo(origin)).toBeNull()
  })

  it('returns false safely from sendWakeOnLan on non-native web', async () => {
    await expect(sendWakeOnLan('aa:bb:cc:dd:ee:ff', '192.168.1.255')).resolves.toBe(false)
  })
})
