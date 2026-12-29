import { afterEach, expect, it, vi } from 'vitest'
import { enterDemoMode, exitDemoMode } from './demoMode'
import { getHiddenProjectPaths, HIDDEN_PROJECTS_CHANGED_EVENT, hideProjectPath } from './hiddenProjects'
import { getProjectPrefs, PROJECT_PREFS_CHANGED_EVENT, recordRecentProject, setProjectNickname, toggleProjectPin } from './projectPrefs'

afterEach(() => { exitDemoMode(); localStorage.clear() })

it('pins, nicknames, recents and hidden projects work in Demo Mode and never mix with the real ones', () => {
  toggleProjectPin('/real')
  hideProjectPath('/real/secret')
  const saved = JSON.stringify({ ...localStorage })
  const told = vi.fn()
  for (const event of [PROJECT_PREFS_CHANGED_EVENT, HIDDEN_PROJECTS_CHANGED_EVENT]) window.addEventListener(event, told)

  enterDemoMode()
  expect(told).toHaveBeenCalledTimes(2) // what is on screen reads its choices again
  expect(getProjectPrefs()).toEqual({ pinnedPaths: [], nicknames: {}, recentPaths: [] })
  expect(getHiddenProjectPaths()).toEqual([])
  toggleProjectPin('/demo')
  setProjectNickname('/demo', 'My demo')
  recordRecentProject('/demo')
  hideProjectPath('/demo/old')
  expect(getProjectPrefs()).toEqual({ pinnedPaths: ['/demo'], nicknames: { '/demo': 'My demo' }, recentPaths: ['/demo'] })
  expect(getHiddenProjectPaths()).toEqual(['/demo/old'])
  expect(JSON.stringify({ ...localStorage })).toBe(saved)

  exitDemoMode()
  expect(getProjectPrefs().pinnedPaths).toEqual(['/real'])
  expect(getHiddenProjectPaths()).toEqual(['/real/secret'])
  enterDemoMode()
  expect(getProjectPrefs().pinnedPaths).toEqual([])
})
