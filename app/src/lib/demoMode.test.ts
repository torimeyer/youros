import { createElement } from 'react'
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import {
  isDemoMode,
  enterDemoMode,
  exitDemoMode,
  resetDemoState,
  subscribeDemoMode,
  demoStorageGuard,
} from './demoMode'
import {
  handleDemoApiFetch,
  createDemoChatTurn,
} from './demoFixtures'
import { DemoModeBanner } from '../components/DemoModeBanner'
import { parseMemoryItems } from '../components/MemoryDrawer'
import { parseApprovalRequest } from '../components/ToolApprovalCard'

function snapshotLocalStorage(): Record<string, string> {
  const out: Record<string, string> = {}
  for (let i = 0; i < window.localStorage.length; i += 1) {
    const key = window.localStorage.key(i)
    if (key !== null) {
      out[key] = window.localStorage.getItem(key) ?? ''
    }
  }
  return out
}

describe('Demo Mode (strictly in-memory)', () => {
  let fetchSpy: ReturnType<typeof vi.spyOn>

  beforeEach(() => {
    window.localStorage.clear()
    window.localStorage.setItem('sentinel-user-pref', '{"theme":"dark"}')
    exitDemoMode()
    fetchSpy = vi.spyOn(window, 'fetch').mockImplementation(() => {
      throw new Error('window.fetch must never be called in Demo Mode')
    })
  })

  afterEach(() => {
    exitDemoMode()
    vi.useRealTimers()
    fetchSpy.mockRestore()
  })

  it('tracks enter, exit, and subscribers in memory without touching localStorage or fetch', () => {
    const beforeStorage = JSON.stringify(snapshotLocalStorage())
    const seen: boolean[] = []
    const unsub = subscribeDemoMode((active) => seen.push(active))

    expect(isDemoMode()).toBe(false)
    enterDemoMode()
    expect(isDemoMode()).toBe(true)
    exitDemoMode()
    expect(isDemoMode()).toBe(false)
    unsub()

    expect(seen).toEqual([true, false])
    expect(fetchSpy).not.toHaveBeenCalled()
    expect(JSON.stringify(snapshotLocalStorage())).toBe(beforeStorage)
  })

  it('supports full interactive lifecycle with zero fetch calls and byte-for-byte unchanged localStorage', async () => {
    const beforeStorage = JSON.stringify(snapshotLocalStorage())

    // 1. Enter Demo Mode
    enterDemoMode()
    expect(isDemoMode()).toBe(true)

    // 2. Check health, session, settings, dashboard, agents, specs, notifications, time
    const healthRes = await handleDemoApiFetch('/api/health')
    expect(healthRes.status).toBe(200)
    expect((await healthRes.json()).status).toBe('ok')

    const sessionRes = await handleDemoApiFetch('/api/remote-access/session')
    expect((await sessionRes.json()).authenticated).toBe(true)

    const settingsRes = await handleDemoApiFetch('/api/settings')
    const settings = await settingsRes.json()
    expect(settings.onboarded).toBe(true)

    const dashRes = await handleDemoApiFetch('/api/dashboard')
    const dash = await dashRes.json()
    expect(dash.counts.open).toBeGreaterThan(0)

    const agentsRes = await handleDemoApiFetch('/api/agents')
    const agentsBody = await agentsRes.json()
    expect(Array.isArray(agentsBody.agents)).toBe(true)
    expect(agentsBody.agents.length).toBeGreaterThanOrEqual(2)

    const specsRes = await handleDemoApiFetch('/api/specs')
    const specsBody = await specsRes.json()
    expect(Array.isArray(specsBody.docs)).toBe(true)
    expect(specsBody.docs.length).toBe(2)

    const notifsRes = await handleDemoApiFetch('/api/notifications')
    const notifs = await notifsRes.json()
    expect(Array.isArray(notifs)).toBe(true)
    expect(notifs.length).toBeGreaterThan(0)

    const timeRes = await handleDemoApiFetch('/api/time/estimate/chat')
    expect(typeof (await timeRes.json()).estimate_sec).toBe('number')

    // 3. Create, complete, reopen, and delete a task in memory
    const tasksBefore = (await (await handleDemoApiFetch('/api/tasks')).json()).tasks
    const createdRes = await handleDemoApiFetch('/api/tasks', {
      method: 'POST',
      body: JSON.stringify({ title: 'Review companion release checklist', priority: 'P1' }),
    })
    expect(createdRes.status).toBe(200)
    const createdTask = await createdRes.json()
    expect(createdTask.title).toBe('Review companion release checklist')
    expect(createdTask.status).toBe('open')

    const closeRes = await handleDemoApiFetch(`/api/tasks/${createdTask.id}/close?source=user`, {
      method: 'POST',
    })
    expect((await closeRes.json()).status).toBe('closed')

    const reopenRes = await handleDemoApiFetch(`/api/tasks/${createdTask.id}/reopen`, {
      method: 'POST',
    })
    expect((await reopenRes.json()).status).toBe('open')

    const delRes = await handleDemoApiFetch(`/api/tasks/${createdTask.id}`, {
      method: 'DELETE',
    })
    expect(delRes.status).toBe(200)
    const tasksAfter = (await (await handleDemoApiFetch('/api/tasks')).json()).tasks
    expect(tasksAfter.length).toBe(tasksBefore.length)

    // 4. Approve the interactive pending tool approval card
    const approvalsRes = await handleDemoApiFetch('/api/chat/tool-approvals')
    const approvalsBody = await approvalsRes.json()
    expect(approvalsBody.approvals.length).toBe(1)
    const approvalId = approvalsBody.approvals[0].id
    expect(approvalsBody.approvals[0].status).toBe('pending')

    // Also verify chat history embeds the parseable approval marker for ToolApprovalCard
    const historyBody = await (await handleDemoApiFetch('/api/chat/history')).json()
    const historyToolResult = historyBody.tabs[0].messages
      .flatMap((m: { toolCalls?: Array<{ result?: string }> }) => m.toolCalls ?? [])
      .map((tc: { result?: string }) => parseApprovalRequest(tc.result))
      .find(Boolean)
    expect(historyToolResult?.approvalId).toBe(approvalId)

    const approveRes = await handleDemoApiFetch(`/api/chat/tool-approvals/${approvalId}/approve`, {
      method: 'POST',
    })
    expect(approveRes.status).toBe(200)
    expect((await approveRes.json()).status).toBe('approved')

    // Re-approving an already decided approval returns 409
    const duplicateApprove = await handleDemoApiFetch(
      `/api/chat/tool-approvals/${approvalId}/approve`,
      { method: 'POST' },
    )
    expect(duplicateApprove.status).toBe(409)

    // 5. Add, forget, and restore a memory fact
    const memInitial = await (await handleDemoApiFetch('/api/memory')).json()
    const parsedInitial = parseMemoryItems(memInitial.content)
    expect(parsedInitial.length).toBeGreaterThanOrEqual(2)

    await handleDemoApiFetch('/api/memory/bullet', {
      method: 'POST',
      body: JSON.stringify({ section: 'Facts', text: 'Ship release notes on Tuesdays' }),
    })
    const memAfterAdd = parseMemoryItems((await (await handleDemoApiFetch('/api/memory')).json()).content)
    expect(memAfterAdd.some((item) => item.text === 'Ship release notes on Tuesdays')).toBe(true)

    const addedItem = memAfterAdd.find((item) => item.text === 'Ship release notes on Tuesdays')!
    await handleDemoApiFetch('/api/memory/user/remove-bullet', {
      method: 'POST',
      body: JSON.stringify({ bullet_text: addedItem.text, line_index: addedItem.lineIndex }),
    })
    const memAfterForget = parseMemoryItems((await (await handleDemoApiFetch('/api/memory')).json()).content)
    expect(memAfterForget.some((item) => item.text === 'Ship release notes on Tuesdays')).toBe(false)

    await handleDemoApiFetch('/api/memory/restore', { method: 'POST' })
    const memAfterRestore = parseMemoryItems((await (await handleDemoApiFetch('/api/memory')).json()).content)
    expect(memAfterRestore.some((item) => item.text === 'Ship release notes on Tuesdays')).toBe(true)

    // 6. Check chat models shape
    const modelsBody = await (await handleDemoApiFetch('/api/chat/models')).json()
    expect(modelsBody.models.map((m: { key: string }) => m.key)).toEqual(['claude', 'codex', 'gemini'])

    // 7. Run a streamed demo chat turn (including approval prompt when asking to run a command)
    vi.useFakeTimers()
    const events: Array<Record<string, unknown>> = []
    const cancel = createDemoChatTurn('Please run the test suite', 'claude-sonnet', (ev) => {
      events.push(ev)
    })
    vi.runAllTimers()
    cancel()

    const eventTypes = events.map((e) => e.type)
    expect(eventTypes).toContain('thinking')
    expect(eventTypes).toContain('model_label')
    expect(eventTypes).toContain('tool_use')
    expect(eventTypes).toContain('tool_result')
    expect(eventTypes).toContain('token')
    expect(eventTypes[eventTypes.length - 1]).toBe('done')

    const toolResultEv = events.find((e) => e.type === 'tool_result')
    const toolResultData = toolResultEv?.data as { result?: string } | undefined
    expect(parseApprovalRequest(toolResultData?.result)).not.toBeNull()

    // 8. Exit and re-enter Demo Mode: state resets cleanly
    exitDemoMode()
    expect(isDemoMode()).toBe(false)
    enterDemoMode()
    const approvalsReset = await (await handleDemoApiFetch('/api/chat/tool-approvals')).json()
    expect(approvalsReset.approvals[0].status).toBe('pending')

    // Zero fetch calls and zero localStorage mutations throughout!
    expect(fetchSpy).not.toHaveBeenCalled()
    expect(JSON.stringify(snapshotLocalStorage())).toBe(beforeStorage)
  })

  it('renders DemoModeBanner and exits Demo Mode when Pair your Mac is clicked', () => {
    const beforeStorage = JSON.stringify(snapshotLocalStorage())
    const onPairMac = vi.fn()
    enterDemoMode()

    render(createElement(DemoModeBanner, { onPairMac }))
    const banner = screen.getByTestId('demo-mode-banner')
    expect(banner).toHaveTextContent('Demo Mode')
    expect(banner.className).toContain('pl-[env(safe-area-inset-left,0px)]')
    expect(banner.className).toContain('pr-[env(safe-area-inset-right,0px)]')

    fireEvent.click(screen.getByTestId('demo-mode-pair-button'))
    expect(isDemoMode()).toBe(false)
    expect(onPairMac).toHaveBeenCalledTimes(1)
    expect(fetchSpy).not.toHaveBeenCalled()
    expect(JSON.stringify(snapshotLocalStorage())).toBe(beforeStorage)
  })

  it('supports denying approvals, cancelling streamed chat turns, and switching demo models', async () => {
    const beforeStorage = JSON.stringify(snapshotLocalStorage())
    enterDemoMode()

    // Deny the initial pending approval
    const denyRes = await handleDemoApiFetch('/api/chat/tool-approvals/demo-approval-1/deny', {
      method: 'POST',
    })
    expect(denyRes.status).toBe(200)
    expect((await denyRes.json()).status).toBe('denied')

    // Stream a regular turn with Codex and Gemini 2.5 Pro
    vi.useFakeTimers()
    const codexEvents: Array<Record<string, unknown>> = []
    createDemoChatTurn('Summarize open tasks', 'codex', (ev) => codexEvents.push(ev))
    vi.runAllTimers()
    expect(codexEvents.find((e) => e.type === 'model_label')?.provider).toBe('codex')
    expect(codexEvents[codexEvents.length - 1]?.type).toBe('done')

    // Cancelling immediately suppresses all further events
    const cancelledEvents: Array<Record<string, unknown>> = []
    const cancel = createDemoChatTurn('Check status', 'gemini-2.5-pro', (ev) =>
      cancelledEvents.push(ev),
    )
    cancel()
    vi.runAllTimers()
    expect(cancelledEvents).toHaveLength(0)

    expect(fetchSpy).not.toHaveBeenCalled()
    expect(JSON.stringify(snapshotLocalStorage())).toBe(beforeStorage)
  })

  it('never leaks pre-seeded private localStorage data and never reads or writes localStorage in Demo Mode', async () => {
    window.localStorage.setItem(
      'myos-tasks-cache',
      JSON.stringify([{ id: 'priv-1', title: 'PRIVATE_TASK_SECRET' }]),
    )
    window.localStorage.setItem(
      'myos-agents-cache',
      JSON.stringify([{ name: 'PRIVATE_AGENT_SECRET', status: 'running' }]),
    )
    window.localStorage.setItem(
      'myos-chat-messages',
      JSON.stringify([{ id: 'priv-m', role: 'user', content: 'PRIVATE_CHAT_SECRET' }]),
    )
    const beforeStorage = JSON.stringify(snapshotLocalStorage())

    const getItemSpy = vi.spyOn(Storage.prototype, 'getItem')
    const setItemSpy = vi.spyOn(Storage.prototype, 'setItem')
    const removeItemSpy = vi.spyOn(Storage.prototype, 'removeItem')
    const clearSpy = vi.spyOn(Storage.prototype, 'clear')

    enterDemoMode()
    expect(demoStorageGuard.isBlocked()).toBe(true)
    expect(demoStorageGuard.readLocalStorage('myos-tasks-cache')).toBeNull()
    expect(demoStorageGuard.writeLocalStorage('demo-write-attempt', 'blocked')).toBe(false)
    expect(demoStorageGuard.removeLocalStorage('myos-tasks-cache')).toBe(false)

    const endpoints = [
      '/api/health',
      '/api/remote-access/session',
      '/api/settings',
      '/api/dashboard',
      '/api/dashboard/compounds',
      '/api/coordination/dashboard',
      '/api/tasks',
      '/api/agents',
      '/api/specs',
      '/api/chat/history',
      '/api/chat/models',
      '/api/chat/memory',
      '/api/memory',
      '/api/memory/count',
      '/api/notifications',
      '/api/chat/tool-approvals',
      '/api/time/estimate/chat',
    ]

    const payloads: string[] = []
    for (const endpoint of endpoints) {
      const res = await handleDemoApiFetch(endpoint)
      expect(res.status).toBe(200)
      payloads.push(await res.text())
    }

    vi.useFakeTimers()
    const chatEvents: Array<Record<string, unknown>> = []
    createDemoChatTurn('Show me all my tasks and chats', 'claude-sonnet', (ev) =>
      chatEvents.push(ev),
    )
    vi.runAllTimers()
    payloads.push(JSON.stringify(chatEvents))

    const combined = payloads.join('\n')
    expect(combined).not.toContain('PRIVATE_TASK_SECRET')
    expect(combined).not.toContain('PRIVATE_AGENT_SECRET')
    expect(combined).not.toContain('PRIVATE_CHAT_SECRET')

    // Assert zero localStorage reads/writes WHILE Demo Mode is active
    // (exiting Demo Mode intentionally re-hydrates the user's real preferences from storage).
    expect(getItemSpy).not.toHaveBeenCalled()
    expect(setItemSpy).not.toHaveBeenCalled()
    expect(removeItemSpy).not.toHaveBeenCalled()
    expect(clearSpy).not.toHaveBeenCalled()
    expect(fetchSpy).not.toHaveBeenCalled()

    resetDemoState()
    exitDemoMode()
    expect(demoStorageGuard.isBlocked()).toBe(false)

    // Exiting Demo Mode must never mutate or overwrite pre-seeded storage
    expect(setItemSpy).not.toHaveBeenCalled()
    expect(removeItemSpy).not.toHaveBeenCalled()
    expect(clearSpy).not.toHaveBeenCalled()
    expect(fetchSpy).not.toHaveBeenCalled()

    getItemSpy.mockRestore()
    setItemSpy.mockRestore()
    removeItemSpy.mockRestore()
    clearSpy.mockRestore()
    expect(JSON.stringify(snapshotLocalStorage())).toBe(beforeStorage)
  })
})
