import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, act, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import Tasks from '../pages/Tasks'
import Agents from '../pages/Agents'
import { ChatPanel } from '../components/ChatPanel'
import { UniversalSearch } from '../components/UniversalSearch'
import { useAppStore } from '../stores/app'
import { useRunningAgentsStore } from '../stores/runningAgents'
import { enterDemoMode, exitDemoMode } from './demoMode'
import {
  RECENT_OPENS_STORAGE_KEY,
  clearRecentOpens,
  loadRecentOpens,
  recordRecentOpen,
} from './recentOpens'

// Provide jsdom stubs used by page layouts.
Element.prototype.scrollIntoView = vi.fn()
Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: vi.fn().mockImplementation((query: string) => ({
    matches: true,
    media: query,
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  })),
})

const PRIVATE_TASK_SECRET = 'PRIVATE_TASK_SECRET_991'
const PRIVATE_AGENT_SECRET = 'PRIVATE_AGENT_SECRET_992'
const PRIVATE_REPO_PATH_SECRET = 'PRIVATE_REPO_PATH_SECRET_993'
const PRIVATE_CHAT_SECRET = 'PRIVATE_CHAT_SECRET_994'
const PRIVATE_RECENT_SECRET = 'PRIVATE_RECENT_SECRET_995'

const SEEDED_TASKS_JSON = JSON.stringify([
  {
    id: 'priv-task-1',
    title: PRIVATE_TASK_SECRET,
    status: 'open',
    priority: 'P0',
    created_at: '2026-04-01T10:00:00Z',
    tags: [],
    label_ids: [],
  },
])

const SEEDED_AGENTS_JSON = JSON.stringify([
  {
    name: PRIVATE_AGENT_SECRET,
    status: 'running',
    source: 'claude-code',
    model: 'claude-sonnet',
    pid: 99999,
    spawned_at: '2026-04-01T10:00:00Z',
    last_heartbeat_at: new Date().toISOString(),
    task: `Working on ${PRIVATE_AGENT_SECRET}`,
    description: `Working on ${PRIVATE_AGENT_SECRET}`,
  },
])

const SEEDED_CHAT_JSON = JSON.stringify([
  {
    id: 'priv-msg-1',
    role: 'user',
    content: PRIVATE_CHAT_SECRET,
    timestamp: '2026-04-01T10:00:00Z',
  },
])

const SEEDED_RECENTS_JSON = JSON.stringify({
  [PRIVATE_REPO_PATH_SECRET]: [
    {
      id: '42',
      kind: 'task',
      title: PRIVATE_RECENT_SECRET,
      to: '/tasks?focus=42',
      openedAt: 1700000000000,
      projectKey: PRIVATE_REPO_PATH_SECRET,
    },
  ],
  __default__: [
    {
      id: 'priv-page',
      kind: 'page',
      title: PRIVATE_RECENT_SECRET,
      to: '/tasks',
      openedAt: 1700000000000,
    },
  ],
})

describe('Demo Mode complete storage & network isolation', () => {
  beforeEach(() => {
    exitDemoMode()
    localStorage.clear()
    sessionStorage.clear()
    useRunningAgentsStore.setState({
      count: 0,
      agents: [],
      connected: false,
      lastUpdatedAt: null,
      lastTerminatedAgent: null,
    })

    // Seed private user data into real localStorage keys before entering Demo Mode.
    localStorage.setItem('myos.tasksCache.v1', SEEDED_TASKS_JSON)
    localStorage.setItem('myos.agentsCache.v1', SEEDED_AGENTS_JSON)
    localStorage.setItem('myos-active-repo-path', PRIVATE_REPO_PATH_SECRET)
    localStorage.setItem('myos-os-name', 'PrivateMacOS')
    localStorage.setItem('myos-chat-messages', SEEDED_CHAT_JSON)
    localStorage.setItem(RECENT_OPENS_STORAGE_KEY, SEEDED_RECENTS_JSON)

    // Pre-populate store with private state as if user was previously paired to a real Mac.
    useAppStore.setState({
      activeRepoPath: PRIVATE_REPO_PATH_SECRET,
      osName: 'PrivateMacOS',
      instanceName: 'PrivateMacWorkspace',
      chatOpen: true,
      defaultChatModel: 'claude',
    })
  })

  afterEach(() => {
    exitDemoMode()
    vi.restoreAllMocks()
  })

  it('never leaks private localStorage data, never writes localStorage, and makes zero real fetch calls in Demo Mode', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(() => {
      throw new Error('Unexpected real network fetch during Demo Mode!')
    })
    const getItemSpy = vi.spyOn(Storage.prototype, 'getItem')
    const setItemSpy = vi.spyOn(Storage.prototype, 'setItem')
    const removeItemSpy = vi.spyOn(Storage.prototype, 'removeItem')

    act(() => {
      enterDemoMode()
    })

    // Immediately upon entering Demo Mode, in-memory app store drops private repo/workspace info.
    const storeInDemo = useAppStore.getState()
    expect(storeInDemo.activeRepoPath).toBeNull()
    expect(storeInDemo.osName).toBe('yourOS')
    expect(storeInDemo.instanceName).toBe('Demo Workspace')
    expect(JSON.stringify(storeInDemo)).not.toContain(PRIVATE_REPO_PATH_SECRET)

    // Store mutations in Demo Mode must NOT write to localStorage.
    // Chat now defaults to closed, so explicitly open it to verify Demo Mode chat isolation.
    act(() => {
      useAppStore.getState().setActiveRepoPath('/demo/sample-repo')
      useAppStore.getState().setOsName('DemoRenamedOS')
      useAppStore.setState({ chatOpen: true })
    })

    // Render Tasks, Agents, ChatPanel, and UniversalSearch in Demo Mode.
    const { container, unmount } = render(
      <MemoryRouter>
        <Tasks />
        <Agents />
        <ChatPanel />
        <UniversalSearch open={true} onClose={() => {}} />
      </MemoryRouter>,
    )

    // Wait for Demo Mode fixtures to hydrate into Tasks, Agents, and ChatPanel.
    await waitFor(() => {
      expect(container.textContent).toContain('Build KeyCraft 65 staggered 68-key keyboard preview UI')
      expect(container.textContent).toContain('Build KeyCraft 65 68-key preview and plate engraving')
      expect(container.textContent).toContain('demo workspace snapshot')
    })

    // Type and send a chat message inside Demo Mode to verify streaming & history save stay isolated.
    const input = screen.getByTestId('chat-input')
    fireEvent.change(input, { target: { value: 'Check status' } })
    fireEvent.keyDown(input, { key: 'Enter' })

    await waitFor(
      () => {
        expect(container.textContent).toContain('Demo reply from Claude Sonnet')
      },
      { timeout: 3000 },
    )

    // 1. ZERO seeded private strings appear anywhere in rendered DOM.
    const renderedText = container.textContent ?? ''
    expect(renderedText).not.toContain(PRIVATE_TASK_SECRET)
    expect(renderedText).not.toContain(PRIVATE_AGENT_SECRET)
    expect(renderedText).not.toContain(PRIVATE_REPO_PATH_SECRET)
    expect(renderedText).not.toContain(PRIVATE_CHAT_SECRET)
    expect(renderedText).not.toContain(PRIVATE_RECENT_SECRET)

    // Recording and clearing recent opens in Demo Mode must stay strictly in memory.
    act(() => {
      recordRecentOpen(
        { id: 'demo-nav', kind: 'page', title: 'Demo Agents', to: '/agents' },
        '/demo/sample-repo',
      )
      clearRecentOpens('/demo/sample-repo')
      clearRecentOpens()
    })

    // 2. ZERO real window.fetch calls happened.
    expect(fetchSpy).not.toHaveBeenCalled()

    // 3. ZERO localStorage writes/removals/reads for any private user cache key during Demo Mode.
    const demoWrittenKeys = setItemSpy.mock.calls.map(([k]) => String(k))
    const demoRemovedKeys = removeItemSpy.mock.calls.map(([k]) => String(k))
    const demoReadKeys = getItemSpy.mock.calls.map(([k]) => String(k))
    for (const protectedKey of [
      'myos.tasksCache.v1',
      'myos.agentsCache.v1',
      'myos-active-repo-path',
      'myos-os-name',
      'myos-chat-messages',
      RECENT_OPENS_STORAGE_KEY,
    ]) {
      expect(demoReadKeys).not.toContain(protectedKey)
      expect(demoWrittenKeys).not.toContain(protectedKey)
      expect(demoRemovedKeys).not.toContain(protectedKey)
    }

    unmount()

    // 4. Exit Demo Mode and verify localStorage retained EVERY seeded value byte-for-byte.
    act(() => {
      exitDemoMode()
    })
    expect(localStorage.getItem('myos.tasksCache.v1')).toBe(SEEDED_TASKS_JSON)
    expect(localStorage.getItem('myos.agentsCache.v1')).toBe(SEEDED_AGENTS_JSON)
    expect(localStorage.getItem('myos-active-repo-path')).toBe(PRIVATE_REPO_PATH_SECRET)
    expect(localStorage.getItem('myos-os-name')).toBe('PrivateMacOS')
    expect(localStorage.getItem('myos-chat-messages')).toBe(SEEDED_CHAT_JSON)
    expect(localStorage.getItem(RECENT_OPENS_STORAGE_KEY)).toBe(SEEDED_RECENTS_JSON)
    expect(loadRecentOpens(PRIVATE_REPO_PATH_SECRET)[0]?.title).toBe(PRIVATE_RECENT_SECRET)
    expect(useAppStore.getState().activeRepoPath).toBe(PRIVATE_REPO_PATH_SECRET)
  })

  it('clears in-memory per-Mac workspace and repo state on youros-session-switch event', () => {
    useAppStore.setState({
      hydrated: true,
      activeRepoPath: PRIVATE_REPO_PATH_SECRET,
      osName: 'MacAlphaOS',
      instanceName: 'Mac Alpha',
      orgName: 'AlphaOrg',
      customAgentTemplates: [
        {
          id: 'tpl-1',
          name: 'Secret Template',
          description: 'Private',
          prompt: 'Do secret work',
        },
      ],
    })

    act(() => {
      window.dispatchEvent(new CustomEvent('youros-session-switch'))
    })

    const next = useAppStore.getState()
    expect(next.hydrated).toBe(false)
    expect(next.activeRepoPath).toBeNull()
    expect(next.osName).toBe('yourOS')
    expect(next.instanceName).toBe('yourOS')
    expect(next.orgName).toBe('')
    expect(next.customAgentTemplates).toEqual([])
  })
})
