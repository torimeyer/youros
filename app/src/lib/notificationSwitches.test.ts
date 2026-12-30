import { expect, it } from 'vitest'
import { savedSwitch } from './notificationSwitches'

it.each([
  [{ 'Agent Complete': true, agent_complete: false }, true],
  [{ agent_complete: false }, false], // Settings used to show this one as on
  [{ notify_agent_complete: false }, false],
  [{ 'Agent Failed': false }, null],
])('Settings shows the switch the alerts follow: %o', (saved, on) => {
  expect(savedSwitch('Agent Complete', saved)).toBe(on)
})
