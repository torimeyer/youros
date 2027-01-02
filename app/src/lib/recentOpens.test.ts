import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import {
  RECENT_OPENS_STORAGE_KEY,
  clearRecentOpens,
  getRecentOpens,
  loadRecentOpens,
  recordRecentOpen,
} from './recentOpens'
import { enterDemoMode, exitDemoMode } from './demoMode'

describe('recentOpens', () => {
  beforeEach(() => {
    exitDemoMode()
    localStorage.clear()
  })

  afterEach(() => {
    exitDemoMode()
    vi.restoreAllMocks()
  })

  it('scopes recent opens by project so tasks with the same ID (42) in two projects do not collide', () => {
    recordRecentOpen(
      {
        id: '42',
        kind: 'task',
        title: 'Alpha task 42',
        to: '/tasks?focus=42',
        subtitle: '#42 · P1',
      },
      '/repos/project-a'
    )
    recordRecentOpen(
      {
        id: '42',
        kind: 'task',
        title: 'Beta task 42',
        to: '/tasks?focus=42',
        subtitle: '#42 · P0',
      },
      '/repos/project-b'
    )

    const alphaRecents = getRecentOpens('/repos/project-a')
    const betaRecents = getRecentOpens('/repos/project-b')
    const defaultRecents = getRecentOpens()

    expect(alphaRecents).toHaveLength(1)
    expect(alphaRecents[0]).toMatchObject({
      id: '42',
      kind: 'task',
      title: 'Alpha task 42',
      projectKey: '/repos/project-a',
    })

    expect(betaRecents).toHaveLength(1)
    expect(betaRecents[0]).toMatchObject({
      id: '42',
      kind: 'task',
      title: 'Beta task 42',
      projectKey: '/repos/project-b',
    })

    expect(defaultRecents).toHaveLength(0)

    // Clearing Project A does not clear Project B
    clearRecentOpens('/repos/project-a')
    expect(loadRecentOpens('/repos/project-a')).toHaveLength(0)
    expect(loadRecentOpens('/repos/project-b')).toHaveLength(1)
    expect(loadRecentOpens('/repos/project-b')[0].title).toBe('Beta task 42')
  })

  it('normalizes trailing slashes on project keys and reads legacy flat arrays', () => {
    localStorage.setItem(
      RECENT_OPENS_STORAGE_KEY,
      JSON.stringify([
        {
          id: 'legacy-1',
          kind: 'page',
          title: 'Legacy Dashboard',
          to: '/',
          openedAt: 1000,
        },
      ])
    )

    expect(loadRecentOpens()).toHaveLength(1)
    expect(loadRecentOpens()[0].title).toBe('Legacy Dashboard')

    recordRecentOpen(
      { id: 't1', kind: 'task', title: 'Slash normalized', to: '/tasks?focus=t1' },
      '/repos/alpha/'
    )
    expect(loadRecentOpens('/repos/alpha')).toHaveLength(1)
    expect(loadRecentOpens('/repos/alpha')[0].projectKey).toBe('/repos/alpha')
  })

  it('isolates Demo Mode completely from real localStorage recent opens', () => {
    recordRecentOpen(
      {
        id: 'priv-42',
        kind: 'task',
        title: 'Secret production roadmap task',
        to: '/tasks?focus=priv-42',
      },
      '/repos/private-work'
    )
    const seededRaw = localStorage.getItem(RECENT_OPENS_STORAGE_KEY)
    expect(seededRaw).toContain('Secret production roadmap task')

    const getItemSpy = vi.spyOn(Storage.prototype, 'getItem')
    const setItemSpy = vi.spyOn(Storage.prototype, 'setItem')
    const removeItemSpy = vi.spyOn(Storage.prototype, 'removeItem')

    enterDemoMode()

    // Seeded real recent opens must NOT appear in Demo Mode
    expect(loadRecentOpens('/repos/private-work')).toEqual([])
    expect(loadRecentOpens()).toEqual([])

    // Recording in Demo Mode stays strictly in memory
    const afterDemoRecord = recordRecentOpen(
      {
        id: 'demo-1',
        kind: 'task',
        title: 'Demo KeyCraft 65 configurator task',
        to: '/tasks?focus=demo-1',
      },
      '/demo/keycraft-65'
    )
    expect(afterDemoRecord).toHaveLength(1)
    expect(loadRecentOpens('/demo/keycraft-65')).toHaveLength(1)

    // Clearing in Demo Mode clears only demo memory
    clearRecentOpens('/demo/keycraft-65')
    expect(loadRecentOpens('/demo/keycraft-65')).toEqual([])
    clearRecentOpens()

    // Zero real localStorage reads, writes, or removals during Demo Mode
    expect(getItemSpy).not.toHaveBeenCalledWith(RECENT_OPENS_STORAGE_KEY)
    expect(setItemSpy).not.toHaveBeenCalledWith(RECENT_OPENS_STORAGE_KEY, expect.anything())
    expect(removeItemSpy).not.toHaveBeenCalledWith(RECENT_OPENS_STORAGE_KEY)

    // Exiting Demo Mode leaves real localStorage byte-for-byte intact
    exitDemoMode()
    expect(localStorage.getItem(RECENT_OPENS_STORAGE_KEY)).toBe(seededRaw)
    expect(loadRecentOpens('/repos/private-work')).toHaveLength(1)
    expect(loadRecentOpens('/repos/private-work')[0].title).toBe('Secret production roadmap task')
  })
})
