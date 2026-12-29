import { fireEvent, render, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import SettingsMenu from './SettingsMenu'

it('the first match can be chosen from the list on a phone', () => {
  const onChange = vi.fn()
  render(
    <SettingsMenu active="look" onChange={onChange} sections={[{ heading: 'You', items: [
      { id: 'look', label: 'Appearance', icon: 'palette' },
      { id: 'alerts', label: 'Notifications', icon: 'notifications' },
      { id: 'notes', label: 'Notes', icon: 'note' },
    ] }]}><p /></SettingsMenu>,
  )
  const list = screen.getByTestId('settings-menu-select') as HTMLSelectElement
  expect(list.value).toBe('look')
  fireEvent.change(screen.getByTestId('settings-search-input'), { target: { value: 'not' } })
  // Not "alerts" already, or choosing it would change nothing.
  expect(list.value).toBe('')
  expect(list).toHaveTextContent('2 matches. Choose one')
  fireEvent.change(list, { target: { value: 'alerts' } })
  expect(onChange).toHaveBeenCalledWith('alerts')
})
